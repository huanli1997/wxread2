"""Cookie 持久化层。

背景：微信读书 Web 端的登录凭证是分层的
    wr_vid  用户 id（长期）
    wr_rt   refresh token（长期，续期接口靠它换新 skey，服务端可能轮换）
    wr_skey access token（约 1.5~2 小时）
    wr_fp   设备指纹（决定多端会话是否互踢）

原脚本每次运行都从 WXREAD_CURL_BASH 里读一份"抓包时冻结"的 cookie，
续期得到的新 wr_skey / 新 wr_rt 只存在内存里，进程退出即丢失。
于是每隔一段时间 wr_rt 的滑动窗口断了，就表现为"登录掉了"。

这里把 cookie 真正落盘：本地文件（Docker / VPS）或 GitHub Gist（Actions 无持久磁盘）。
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from typing import Dict, Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_FILE = os.getenv("COOKIE_FILE", "./data/cookies.json")
# 只关心登录态相关的 key，写日志时用它们做 diff，不打印值
SENSITIVE_KEYS = ("wr_vid", "wr_skey", "wr_rt", "wr_fp", "wr_rcvr")


class CookieStore:
    """存储接口。实现类只需要关心"整份 cookie 字典的读写" """

    name = "base"

    def load(self) -> Dict[str, str]:
        raise NotImplementedError

    def save(self, cookies: Dict[str, str]) -> None:
        raise NotImplementedError


class NullCookieStore(CookieStore):
    """什么都不存。用于调试或确认当前行为，等价于改造前的状态。"""

    name = "none"

    def load(self) -> Dict[str, str]:
        return {}

    def save(self, cookies: Dict[str, str]) -> None:
        logger.warning("Cookie 未持久化（backend=none），本次续期结果将在进程退出后丢失")


class FileCookieStore(CookieStore):
    """本地 JSON 文件。Docker 部署时把 ./data 挂成 volume 即可长期保留。"""

    name = "file"

    def __init__(self, path: str = DEFAULT_FILE):
        self.path = path

    def load(self) -> Dict[str, str]:
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
            cookies = payload.get("cookies") or payload
            if not isinstance(cookies, dict):
                raise ValueError("cookies 字段不是对象")
            logger.info("已从 %s 载入 %d 个 cookie", self.path, len(cookies))
            return {str(k): str(v) for k, v in cookies.items()}
        except (OSError, ValueError) as exc:
            # 文件损坏不该让整次任务失败，退回环境变量里的种子 cookie
            logger.warning("读取 %s 失败，忽略：%s", self.path, exc)
            return {}

    def save(self, cookies: Dict[str, str]) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        try:
            os.makedirs(directory, exist_ok=True)
            payload = {"cookies": cookies, "updated_at": int(__import__("time").time())}
            # 先写临时文件再原子替换，避免进程被 kill 时留下半个 JSON
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".cookies-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(payload, fp, ensure_ascii=False)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
            logger.info("cookie 已写入 %s（%d 个）", self.path, len(cookies))
        except OSError as exc:
            logger.error("写入 %s 失败：%s", self.path, exc)


class GistCookieStore(CookieStore):
    """GitHub Gist 后端。给 GitHub Actions 用——runner 每次都是干净的，磁盘留不住东西。

    需要一个带 gist 权限的 PAT（GH_GIST_TOKEN），Gist 本身设成 secret 即可。
    """

    name = "gist"

    def __init__(self, gist_id: str, token: str, filename: str = "wxread_cookies.json"):
        self.gist_id = gist_id
        self.token = token
        self.filename = filename
        self.api = f"https://api.github.com/gists/{gist_id}"
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }

    def load(self) -> Dict[str, str]:
        try:
            resp = requests.get(self.api, headers=self.headers, timeout=15)
            resp.raise_for_status()
            file_info = (resp.json().get("files") or {}).get(self.filename) or {}
            content = file_info.get("content") or ""
            if not content.strip():
                logger.info("Gist 中还没有 %s，本次用环境变量初始化", self.filename)
                return {}
            cookies = json.loads(content).get("cookies") or {}
            logger.info("已从 Gist 载入 %d 个 cookie", len(cookies))
            return {str(k): str(v) for k, v in cookies.items()}
        except (requests.RequestException, ValueError) as exc:
            logger.warning("从 Gist 读取 cookie 失败，忽略：%s", exc)
            return {}

    def save(self, cookies: Dict[str, str]) -> None:
        body = {
            "files": {
                self.filename: {
                    "content": json.dumps({"cookies": cookies}, ensure_ascii=False, indent=1)
                }
            }
        }
        try:
            resp = requests.patch(self.api, headers=self.headers, json=body, timeout=15)
            resp.raise_for_status()
            logger.info("cookie 已写回 Gist（%d 个）", len(cookies))
        except requests.RequestException as exc:
            logger.error("写回 Gist 失败：%s", exc)


def build_store() -> CookieStore:
    """按环境变量选择后端。

    COOKIE_STORE = file | gist | none
    未显式指定时：配了 GH_GIST_ID 就走 gist，否则走本地文件。
    """
    backend = (os.getenv("COOKIE_STORE") or "").strip().lower()
    if not backend:
        backend = "gist" if os.getenv("GH_GIST_ID") else "file"

    if backend == "none":
        return NullCookieStore()
    if backend == "gist":
        gist_id = os.getenv("GH_GIST_ID", "")
        token = os.getenv("GH_GIST_TOKEN", "")
        if not gist_id or not token:
            logger.warning("COOKIE_STORE=gist 但缺少 GH_GIST_ID / GH_GIST_TOKEN，退回本地文件")
            return FileCookieStore()
        return GistCookieStore(gist_id, token)
    return FileCookieStore()


def diff_cookie_keys(old: Optional[Dict[str, str]], new: Dict[str, str]) -> str:
    """只返回发生变化的 cookie 名，用于日志（绝不打印值/长度/前后缀）。"""
    old = old or {}
    changed = [k for k in new if old.get(k) != new.get(k) and k in SENSITIVE_KEYS]
    return ", ".join(sorted(changed)) or "无"
