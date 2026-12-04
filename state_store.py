"""运行状态持久化。

目前只存一件事：今天是否已经完成阅读。

为什么需要它
------------
触发来自仓库外的定时器（cron-job.org，北京时间每天 01:37 / 09:37 / 17:37）。
它的角色只是「确保有人叫醒任务」，并不判断今天读没读，所以同一天会被叫醒 3 次。
多叫几次不能读几遍，因此需要一块跨进程的地方记一笔"今天已经读过了"，
让当天后两次看到就退出（退出前顺手续期，见 main.py 的 keep_warm）。

仓库里还留着两条 schedule 当外部定时器失灵时的兜底，同样靠这块状态去重。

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
        logger.warning("运行状态未持久化（backend=none），每次触发都会执行，去重不生效")

    def already_done(self, day: str):
        return None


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

    def already_done(self, day: str):
        """今天（按北京时间）是否已经读满。是则返回上次的状态，否则 None。

        只认 status=ok：失败的那次不留记录，当天后面的触发才有机会补跑。
        """
        prev = self.load()
        if prev.get("date") == day and prev.get("status") == "ok":
            return prev
        return None

    def last(self) -> Dict[str, str]:
        return self.load()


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
