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

import base64
import json
import logging
import os
import tempfile
import time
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

    def __init__(self, path: str = DEFAULT_FILE, label: str = "cookie"):
        self.path = path
        self.label = label  # 用于日志区隔：同一个类也拿来存运行状态

    def load(self) -> Dict[str, str]:
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
            cookies = payload.get("cookies") or payload
            if not isinstance(cookies, dict):
                raise ValueError("cookies 字段不是对象")
            logger.info("已从 %s 载入 %d 个 %s", self.path, len(cookies), self.label)
            return {str(k): str(v) for k, v in cookies.items()}
        except (OSError, ValueError) as exc:
            # 文件损坏不该让整次任务失败，退回环境变量里的种子 cookie
            logger.warning("读取 %s 失败，忽略：%s", self.path, exc)
            return {}

    def save(self, cookies: Dict[str, str]) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        try:
            os.makedirs(directory, exist_ok=True)
            payload = {"cookies": cookies, "updated_at": int(time.time())}
            # 先写临时文件再原子替换，避免进程被 kill 时留下半个 JSON
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".cookies-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(payload, fp, ensure_ascii=False)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
            logger.info("%s 已写入 %s（%d 个）", self.label, self.path, len(cookies))
        except OSError as exc:
            logger.error("写入 %s 失败：%s", self.path, exc)


class GistCookieStore(CookieStore):
    """GitHub Gist 后端。给 GitHub Actions 用——runner 每次都是干净的，磁盘留不住东西。

    需要一个带 gist 权限的 PAT（GH_GIST_TOKEN），Gist 本身设成 secret 即可。
    """

    name = "gist"

    def __init__(
        self,
        gist_id: str,
        token: str,
        filename: str = "wxread_cookies.json",
        label: str = "cookie",
    ):
        self.gist_id = gist_id
        self.token = token
        self.filename = filename
        self.label = label  # 同一个 Gist 里还可以放运行状态，靠 label 区分日志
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
            logger.info("已从 Gist 载入 %d 个 %s", len(cookies), self.label)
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
            logger.info("%s 已写回 Gist（%d 个）", self.label, len(cookies))
        except requests.RequestException as exc:
            logger.error("写回 Gist 失败：%s", exc)


class RepoBranchCookieStore(CookieStore):
    """把登录态提交到仓库的一个独立分支（默认 state）。

    给 GitHub Actions 用：workflow 自带的 GITHUB_TOKEN 就能读写自己的仓库，
    不需要额外 PAT，也不需要 Gist。前提是仓库为 private，否则 cookie 会公开可见。

    分支不存在时会自动从默认分支拉一个出来，主分支保持干净。
    """

    name = "branch"

    def __init__(
        self,
        repo: str = "",
        token: str = "",
        branch: str = "",
        path: str = "cookies.json",
        label: str = "cookie",
    ):
        self.repo = repo or os.getenv("GITHUB_REPOSITORY", "")
        # GH_STATE_TOKEN 可覆盖，默认用 workflow 自带的 GITHUB_TOKEN
        self.token = token or os.getenv("GH_STATE_TOKEN") or os.getenv("GITHUB_TOKEN", "")
        self.branch = branch or os.getenv("STATE_BRANCH", "state")
        self.path = path
        self.label = label
        self._private: Optional[bool] = None
        self.api = "https://api.github.com"
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _file_url(self) -> str:
        return f"{self.api}/repos/{self.repo}/contents/{self.path}"

    def _default_branch(self) -> str:
        resp = requests.get(f"{self.api}/repos/{self.repo}", headers=self.headers, timeout=15)
        resp.raise_for_status()
        return resp.json()["default_branch"]

    def _is_private(self) -> bool:
        """公开仓库绝不能把 cookie 写进分支，否则等于把登录凭证公开。"""
        if self._private is None:
            try:
                resp = requests.get(
                    f"{self.api}/repos/{self.repo}", headers=self.headers, timeout=15
                )
                resp.raise_for_status()
                self._private = bool(resp.json().get("private"))
            except requests.RequestException as exc:
                logger.warning("查询仓库可见性失败，按私有处理：%s", exc)
                self._private = True
        return self._private

    def _ensure_branch(self) -> bool:
        ref_url = f"{self.api}/repos/{self.repo}/git/ref/heads/{self.branch}"
        resp = requests.get(ref_url, headers=self.headers, timeout=15)
        if resp.status_code == 200:
            return True
        if resp.status_code not in (404, 409):
            logger.error("检查状态分支失败：HTTP %s %s", resp.status_code, resp.text[:150])
            return False

        base = self._default_branch()
        base_resp = requests.get(
            f"{self.api}/repos/{self.repo}/git/ref/heads/{base}", headers=self.headers, timeout=15
        )
        base_resp.raise_for_status()
        sha = base_resp.json()["object"]["sha"]

        created = requests.post(
            f"{self.api}/repos/{self.repo}/git/refs",
            headers=self.headers,
            json={"ref": f"refs/heads/{self.branch}", "sha": sha},
            timeout=15,
        )
        if created.status_code == 201:
            logger.info("已从 %s 创建状态分支 %s", base, self.branch)
            return True
        # 并发场景下别人先建好了也算成功
        if created.status_code == 422:
            return True
        logger.error("创建状态分支失败：HTTP %s %s", created.status_code, created.text[:150])
        return False

    def load(self) -> Dict[str, str]:
        if not self.repo or not self.token:
            logger.warning("缺少 GITHUB_REPOSITORY / GITHUB_TOKEN，无法从状态分支读取")
            return {}
        try:
            resp = requests.get(
                self._file_url(),
                headers=self.headers,
                params={"ref": self.branch},
                timeout=15,
            )
            if resp.status_code == 404:
                logger.info("状态分支 %s 还没有 %s，按空处理", self.branch, self.path)
                return {}
            resp.raise_for_status()
            raw = base64.b64decode(resp.json()["content"]).decode("utf-8")
            cookies = json.loads(raw).get("cookies") or {}
            logger.info("已从 %s 分支载入 %d 个 %s", self.branch, len(cookies), self.label)
            return {str(k): str(v) for k, v in cookies.items()}
        except (requests.RequestException, ValueError, KeyError) as exc:
            logger.warning("从状态分支读取 cookie 失败，忽略：%s", exc)
            return {}

    def save(self, cookies: Dict[str, str]) -> None:
        if not self.repo or not self.token:
            logger.error("缺少 GITHUB_REPOSITORY / GITHUB_TOKEN，cookie 无法落盘")
            return
        if not self._is_private():
            logger.error(
                "仓库是公开的，已拒绝把登录态写进 %s 分支——那会公开泄露 cookie。"
                "请配置 GH_GIST_ID / GH_GIST_TOKEN，或把仓库设为 private。",
                self.branch,
            )
            return
        if not self._ensure_branch():
            return

        sha = None
        try:
            head = requests.get(
                self._file_url(), headers=self.headers, params={"ref": self.branch}, timeout=15
            )
            if head.status_code == 200:
                sha = head.json().get("sha")
        except requests.RequestException as exc:
            logger.warning("读取 cookies.json 版本失败，按新建处理：%s", exc)

        body = {
            "message": f"chore: 更新登录态 {time.strftime('%Y-%m-%d %H:%M')}",
            "content": base64.b64encode(
                json.dumps({"cookies": cookies}, ensure_ascii=False).encode("utf-8")
            ).decode("ascii"),
            "branch": self.branch,
        }
        if sha:
            body["sha"] = sha

        try:
            resp = requests.put(self._file_url(), headers=self.headers, json=body, timeout=20)
            if resp.status_code in (200, 201):
                logger.info("%s 已提交到 %s 分支（%d 个）", self.label, self.branch, len(cookies))
            else:
                logger.error("提交到状态分支失败：HTTP %s %s", resp.status_code, resp.text[:150])
        except requests.RequestException as exc:
            logger.error("提交到状态分支失败：%s", exc)


def build_store() -> CookieStore:
    """按环境变量选择后端。

    COOKIE_STORE = gist | branch | file | none
    未显式指定时的优先级：
      1. 配了 GH_GIST_ID      -> gist（公开仓库只能走这个，或 file）
      2. 在 Actions 环境里    -> branch（仅限私有仓库）
      3. 其它                 -> file
    """
    backend = (os.getenv("COOKIE_STORE") or "").strip().lower()
    if not backend:
        if os.getenv("GH_GIST_ID"):
            backend = "gist"
        elif os.getenv("GITHUB_ACTIONS") == "true":
            backend = "branch"
        else:
            backend = "file"

    if backend == "none":
        return NullCookieStore()
    if backend == "branch":
        return RepoBranchCookieStore()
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
