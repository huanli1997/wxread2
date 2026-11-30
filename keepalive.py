"""keepalive.py 只做一件事：续期登录态，把新 cookie 落盘。

wr_rt 的续期是"滑动窗口"——连着几天不续，窗口就断了。
只靠每天一次阅读任务续期，窗口一旦错过就没有第二次机会；
建议每 6 小时跑一次本脚本（开销只有一个 HTTP 请求）。

失败会以非 0 退出码返回，方便 cron / 监控发现。
"""
import logging
import sys

from config import PUSH_METHOD, cookies, headers
from cookie_store import build_store
from log_utils import setup_logging
from push import push
from weread import WereadClient

logger = logging.getLogger(__name__)


def main() -> int:
    setup_logging()
    store = build_store()
    client = WereadClient(headers=headers, cookies=cookies, store=store)

    if not client.has("wr_rt"):
        message = "cookie 中缺少 wr_rt，无法长期续期，请重新抓包。"
        logger.error(message)
        push(message, PUSH_METHOD, is_success=False)
        return 2

    if client.renew():
        logger.info("keepalive 成功")
        return 0

    message = "keepalive 续期失败，登录态可能已失效，请重新抓包更新 WXREAD_CURL_BASH。"
    logger.error(message)
    push(message, PUSH_METHOD, is_success=False)
    return 1


if __name__ == "__main__":
    sys.exit(main())
