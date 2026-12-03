"""微信读书 Web 端客户端封装：签名、阅读上报、Cookie 续期。

相比原 main.py 的改动：
1. 用 requests.Session 承载 cookie，响应里的 Set-Cookie 会被自动合并（包括续期轮换的 wr_rt）
2. 每次 cookie 变化立即落盘，进程退出不丢
3. 带连接级重试（429/5xx/连接错误），并区分"鉴权错误"和"业务错误"
"""
from __future__ import annotations

import hashlib
import json
import logging
import urllib.parse
from typing import Dict, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from cookie_store import CookieStore, diff_cookie_keys

logger = logging.getLogger(__name__)

KEY = "3c5c8717f3daf09iop3423zafeqoi"
BASE_URL = "https://weread.qq.com"
READ_URL = f"{BASE_URL}/web/book/read"
RENEW_URL = f"{BASE_URL}/web/login/renewal"
CHAPTER_INFO_URL = f"{BASE_URL}/web/book/chapterInfos"

REQUEST_TIMEOUT = (10, 30)
# -2010 用户不存在/缺 wr_skey  -2012 登录超时  -2013 登录失效  -2041 鉴权失败
AUTH_ERROR_CODES = {-2010, -2012, -2013, -2041}

# 服务端对续期请求体比较挑，三个变体依次尝试（沿用原实现）
COOKIE_PAYLOADS = (
    {"rq": "%2Fweb%2Fbook%2Fread", "ql": False},
    {"rq": "%2Fweb%2Fbook%2Fread", "ql": True},
    {"rq": "%2Fweb%2Fbook%2Fread"},
)


def encode_data(data: Dict[str, object]) -> str:
    """按 key 排序后拼成 a=1&b=2，值做 urlencode。"""
    return "&".join(
        f"{k}={urllib.parse.quote(str(data[k]), safe='')}" for k in sorted(data.keys())
    )


def sign_sg(ts: int, rn: int) -> str:
    """read 接口的 sg 参数：sha256(ts + rn + 盐)。"""
    return hashlib.sha256(f"{ts}{rn}{KEY}".encode()).hexdigest()


def cal_hash(input_string: str) -> str:
    """求 read 接口的 s 参数校验和。"""
    _7032f5 = 0x15051505
    _cc1055 = _7032f5
    length = len(input_string)
    _19094e = length - 1

    while _19094e > 0:
        _7032f5 = 0x7FFFFFFF & (
            _7032f5 ^ ord(input_string[_19094e]) << (length - _19094e) % 30
        )
        _cc1055 = 0x7FFFFFFF & (
            _cc1055 ^ ord(input_string[_19094e - 1]) << _19094e % 30
        )
        _19094e -= 2

    return hex(_7032f5 + _cc1055)[2:].lower()


class WereadClient:
    def __init__(self, headers: Dict[str, str], cookies: Dict[str, str], store: CookieStore):
        self.store = store
        self.session = requests.Session()
        self.session.headers.update(headers)
        self.session.headers.setdefault("origin", BASE_URL)
        self.session.headers.setdefault("referer", f"{BASE_URL}/")

        retry = Retry(
            total=3,
            connect=3,
            read=3,
            backoff_factor=1.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST", "HEAD"}),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_maxsize=4)
        self.session.mount("https://", adapter)

        # 种子 cookie：优先用已持久化的，首次运行才落地环境变量里的那份
        stored = store.load()
        self.session.cookies.update(stored or cookies)
        self._snapshot = self.cookie_dict()
        if stored:
            logger.info("使用已持久化的登录态（wr_skey 是否过期由续期兜底）")
        else:
            logger.info("首次运行，使用环境变量中的 cookie 作为种子并持久化")
            self._persist(self._snapshot)

    # ---------- cookie 维护 ----------

    def cookie_dict(self) -> Dict[str, str]:
        """合并后的 cookie。注意 requests 的 jar 可能同名多条（不同 domain），get_dict 取后写值。"""
        return {c.name: c.value for c in self.session.cookies}

    def _normalize(self) -> Dict[str, str]:
        """把 jar 拍平成一个 domain-less 的字典，避免同名 cookie 在请求头里重复。"""
        merged = self.cookie_dict()
        self.session.cookies.clear()
        for name, value in merged.items():
            self.session.cookies.set(name, value)
        return merged

    def _persist(self, cookies: Dict[str, str]) -> None:
        self.store.save(cookies)

    def _sync_cookies(self) -> Dict[str, str]:
        """请求后调用：拍平 jar，若有变化则落盘。"""
        current = self._normalize()
        if current != self._snapshot:
            logger.info("登录态已更新：%s", diff_cookie_keys(self._snapshot, current))
            self._snapshot = current
            self._persist(current)
        return current

    def has(self, name: str) -> bool:
        return bool(self.cookie_dict().get(name))

    # ---------- 接口 ----------

    def renew(self) -> bool:
        """调续期接口，换取新的 wr_skey（可能同时轮换 wr_rt）。

        判定成功只看服务端返回：succ=1 且没有鉴权错误码。
        注意「拿到新 wr_skey」是可选的——当前 wr_skey 还没过期时，
        服务端会直接返回 succ=1 而不轮换，这同样是续期成功，
        不能当成失败（原实现会因此误报，导致 keepalive 白跑）。
        只有明确失败时才不落盘，避免覆盖现有凭证。
        """
        before = self.cookie_dict()
        if not before:
            logger.error(
                "cookie 为空，无法续期——请检查 WXREAD_CURL_BASH 是否被正确解析"
                "（需要包含 -H 'Cookie: ...' 或 -b '...'）"
            )
            return False
        old_skey = before.get("wr_skey")

        for payload in COOKIE_PAYLOADS:
            try:
                resp = self.session.post(
                    RENEW_URL,
                    data=json.dumps(payload, separators=(",", ":")),
                    headers={"content-type": "application/json"},
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException as exc:
                logger.warning("续期请求异常（payload=%s）：%s", payload, exc)
                continue

            try:
                body = resp.json()
            except ValueError:
                body = {}

            succ, err = body.get("succ"), body.get("errCode")
            succ_ok = str(succ) == "1"
            try:
                err_int = int(err) if err is not None else None
            except (TypeError, ValueError):
                err_int = None

            current = self._sync_cookies()
            new_skey = current.get("wr_skey")

            # succ=1 且不是鉴权错误，就算成功；wr_skey 轮换了更好
            if resp.status_code == 200 and succ_ok and err_int not in AUTH_ERROR_CODES:
                if new_skey and new_skey != old_skey:
                    logger.info("续期成功，wr_skey 已更新")
                else:
                    logger.info("续期成功，服务端未轮换 wr_skey（当前凭证仍有效）")
                return True

            logger.warning(
                "续期未生效：HTTP %s，succ=%s，errCode=%s",
                resp.status_code,
                succ,
                err,
            )

        return False

    def read(self, payload: Dict[str, object]) -> Tuple[Optional[dict], Optional[int], int]:
        """上报一次阅读。返回 (响应体, errCode, HTTP 状态码)。"""
        body = dict(payload)
        body.pop("s", None)
        body["s"] = cal_hash(encode_data(body))

        try:
            resp = self.session.post(
                READ_URL,
                data=json.dumps(body, separators=(",", ":")),
                headers={"content-type": "application/json"},
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            logger.error("read 请求失败：%s", exc)
            return None, None, 0

        try:
            data = resp.json()
        except ValueError:
            # 401/403 说明是登录态问题，不是网络问题：交给上层走「续期重试」，
            # 而不是按网络失败退避重试（重试一百次也不会成功）。
            if resp.status_code in (401, 403):
                logger.warning("read 返回 HTTP %s（非 JSON），按鉴权失败处理", resp.status_code)
                return {"errMsg": f"HTTP {resp.status_code}"}, -2013, resp.status_code
            logger.error("read 返回非 JSON，HTTP %s", resp.status_code)
            return None, None, resp.status_code

        self._sync_cookies()
        err_code = data.get("errCode")
        return data, (int(err_code) if err_code is not None else None), resp.status_code

    def fix_synckey(self, book_id: str) -> bool:
        """拿不到 synckey 时，用 chapterInfos 触发一次同步。"""
        try:
            resp = self.session.post(
                CHAPTER_INFO_URL,
                data=json.dumps({"bookIds": [book_id]}, separators=(",", ":")),
                headers={"content-type": "application/json"},
                timeout=REQUEST_TIMEOUT,
            )
            return resp.status_code == 200
        except requests.RequestException as exc:
            logger.warning("synckey 修复请求失败：%s", exc)
            return False
