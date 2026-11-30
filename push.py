"""推送模块：把运行结果推到手机。

支持四种渠道，由环境变量 PUSH_METHOD 选择：
  pushplus / serverchan / wxpusher / telegram

Server酱有两代产品，SendKey 格式不同，这里自动识别：
  - Server酱³（sc3，推送到「Server酱」App 通知栏）
      SendKey 形如 sctp12345tXXXX，uid 从 key 里提取
      接口 https://<uid>.push.ft07.com/send/<sendkey>.send
  - Server酱 Turbo（推到微信服务号）
      SendKey 形如 SCTxxxxxx
      接口 https://sctapi.ftqq.com/<sendkey>.send

重试策略：最多 3 次，间隔 2s / 6s。原实现是 5 次 × sleep(180~360)，
最坏会挂住半小时——推送失败不该拖累主任务，所以整体上限压到 10 秒内。
"""
import json
import logging
import os
import re
import time

import requests

from config import (
    PUSHPLUS_TOKEN,
    SERVERCHAN_SPT,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    WXPUSHER_SPT,
)

logger = logging.getLogger(__name__)

RETRY_DELAYS = (2, 6)          # 第 2、3 次尝试前的等待秒数
REQUEST_TIMEOUT = 10

# Server酱³ 的 uid 藏在 sendkey 里：sctp{uid}t...
SC3_UID_PATTERN = re.compile(r"^sctp(\d+)t", re.IGNORECASE)


class PushNotification:
    def __init__(self):
        self.pushplus_url = "https://www.pushplus.plus/send"
        self.telegram_url = "https://api.telegram.org/bot{}/sendMessage"
        self.server_chan_turbo_url = "https://sctapi.ftqq.com/{}.send"
        self.server_chan3_url = "https://{uid}.push.ft07.com/send/{key}.send"
        self.wxpusher_simple_url = "https://wxpusher.zjiecode.com/api/send/message/{}/{}"
        self.headers = {"Content-Type": "application/json"}
        self.proxies = {
            "http": os.getenv("http_proxy"),
            "https": os.getenv("https_proxy"),
        }

    # ---------- 通用 ----------

    def _request(self, name, func):
        """带短重试地执行一次推送请求。func 返回 True 表示成功。"""
        for attempt, delay in enumerate((0,) + RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            try:
                if func():
                    return True
            except requests.exceptions.RequestException as exc:
                logger.error("%s 推送失败（第 %d 次）：%s", name, attempt + 1, exc)
        logger.error("%s 推送最终失败，已放弃（不影响主任务）", name)
        return False

    # ---------- 各渠道 ----------

    def push_pushplus(self, content, token, is_success):
        title = f"微信阅读-{'成功' if is_success else '失败'}"

        def send():
            resp = requests.post(
                self.pushplus_url,
                data=json.dumps({"token": token, "title": title, "content": content}).encode("utf-8"),
                headers=self.headers,
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            logger.info("PushPlus 响应: %s", resp.text[:200])
            return True

        return self._request("PushPlus", send)

    def push_serverchan(self, content, spt, is_success):
        """Server酱，自动区分³和 Turbo。"""
        title = f"微信阅读-{'成功' if is_success else '失败'}"
        spt = (spt or "").strip()
        if not spt:
            logger.error("SERVERCHAN_SPT 为空，无法推送")
            return False

        m = SC3_UID_PATTERN.match(spt)
        if m:
            url = self.server_chan3_url.format(uid=m.group(1), key=spt)
            name = "Server酱³"
            payload = {"title": title, "desp": content}
        else:
            url = self.server_chan_turbo_url.format(spt)
            name = "Server酱Turbo"
            payload = {"title": title, "desp": content}

        def send():
            resp = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            body = resp.text[:200]
            logger.info("%s 响应: %s", name, body)
            # 两家都返回 JSON，code 非 0 视为失败
            try:
                data = resp.json()
                code = data.get("code")
                if code not in (None, 0):
                    logger.error("%s 返回业务错误：%s", name, body)
                    return False
            except ValueError:
                pass
            return True

        return self._request(name, send)

    def push_telegram(self, content, bot_token, chat_id):
        url = self.telegram_url.format(bot_token)
        payload = {"chat_id": chat_id, "text": content, "disable_web_page_preview": True}

        def send():
            # runner 在境外通常直连就通；有代理时先走代理
            try:
                resp = requests.post(url, json=payload, proxies=self.proxies, timeout=30)
            except requests.exceptions.RequestException:
                resp = requests.post(url, json=payload, timeout=30)
            logger.info("Telegram 响应: %s", resp.text[:200])
            resp.raise_for_status()
            return True

        return self._request("Telegram", send)

    def push_wxpusher(self, content, spt):
        url = self.wxpusher_simple_url.format(spt, content)

        def send():
            resp = requests.get(url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            logger.info("WxPusher 响应: %s", resp.text[:200])
            return True

        return self._request("WxPusher", send)


def push(content, method, is_success=True):
    notifier = PushNotification()

    if method in (None, ""):
        logger.warning("未配置推送渠道，跳过推送。")
        return False

    method = str(method).strip().lower()

    if method == "pushplus":
        return notifier.push_pushplus(content, PUSHPLUS_TOKEN, is_success)
    if method in ("serverchan", "serverchan3", "sc3"):
        return notifier.push_serverchan(content, SERVERCHAN_SPT, is_success)
    if method == "telegram":
        return notifier.push_telegram(content, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)
    if method == "wxpusher":
        return notifier.push_wxpusher(content, WXPUSHER_SPT)

    logger.warning(
        "无效的通知渠道 '%s'，已跳过推送。支持：pushplus、serverchan、telegram、wxpusher", method
    )
    return False
