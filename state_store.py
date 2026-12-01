"""运行状态持久化。

目前只存一件事：今天是否已经完成阅读。

为什么需要它
------------
deploy.yml 配了两条 cron 槽位（北京时间 01:07 和 11:07），用来兜住
GitHub 偶尔丢弃定时任务的问题——一天只有一次机会的话，丢一次就少一天。
但两条 cron 都成功时不能读两遍，所以需要一块跨进程的地方记一笔
"今天已经读过了"，让第二个槽位看到就退出。

存储怎么选
----------
直接复用 cookie_store 的后端（Gist / 状态分支 / 本地文件），只换一个
文件路径，不再重写一套网络读写。后端里的载荷形状本来就是
{"cookies": {...}}，这里塞进去的是一个普通字符串字典，形状一致。
"""
from __future__ import annotations

import logging
import os
from typing import Dict

import cookie_store
from cookie_store import FileCookieStore, GistCookieStore, RepoBranchCookieStore

logger = logging.getLogger(__name__)

STATE_FILE = os.getenv("STATE_FILE", "./data/state.json")
STATE_GIST_FILENAME = "wxread_state.json"
STATE_BRANCH_PATH = "state.json"


class NoopStateStore:
    """不持久化。后端为 none 时使用，去重自然失效（每次都会读）。"""

    name = "none"

    def load(self) -> Dict[str, str]:
        return {}

    def save(self, state: Dict[str, str]) -> None:
        logger.warning("运行状态未持久化（backend=none），两条 cron 都会执行，去重不生效")


class _StateStore:
    """把任意 cookie 后端当作 key-value 存储来用。"""

    def __init__(self, backend, name: str):
        self.backend = backend
        self.name = name

    def load(self) -> Dict[str, str]:
        try:
            return {str(k): str(v) for k, v in (self.backend.load() or {}).items()}
        except Exception as exc:  # 状态读不到最多导致重复阅读，不该让任务挂掉
            logger.warning("读取运行状态失败，按「今天还没读过」处理：%s", exc)
            return {}

    def save(self, state: Dict[str, str]) -> None:
        try:
            self.backend.save({str(k): str(v) for k, v in state.items()})
        except Exception as exc:  # 状态写不进去只影响去重，不影响本次阅读
            logger.warning("写入运行状态失败（不影响本次阅读）：%s", exc)


def build_state_store(cookie_backend=None) -> object:
    """跟着 cookie 后端走，只是换个文件名/路径。

    公开仓库的 cookie 走 Gist，状态也走 Gist（同一份 Gist 的另一个文件）；
    本地/Docker 走文件；私有仓库的 branch 后端则写到同分支的 state.json。
    """
    backend = cookie_backend or cookie_store.build_store()

    if isinstance(backend, GistCookieStore):
        return _StateStore(
            GistCookieStore(
                backend.gist_id,
                backend.token,
                filename=STATE_GIST_FILENAME,
                label="state",
            ),
            "gist",
        )
    if isinstance(backend, RepoBranchCookieStore):
        return _StateStore(
            RepoBranchCookieStore(branch=backend.branch, path=STATE_BRANCH_PATH, label="state"),
            "branch",
        )
    if isinstance(backend, FileCookieStore):
        return _StateStore(FileCookieStore(STATE_FILE, label="state"), "file")
    return NoopStateStore()
