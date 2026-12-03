"""只做一件事：续期登录态，把轮换出来的新 cookie 落盘。

为什么要单独跑
--------------
wr_rt（refresh token）是滑动续期：连着几天不用，窗口就断了，表现为「登录掉了」。
只靠每天一次阅读任务续期，等于一天只有一次机会；本脚本每 6 小时跑一次，
开销只有一两个 HTTP 请求。

GitHub Actions 的 schedule 同样会延迟甚至丢，所以 keepalive.yml 被丢弃时
不必紧张——真正的兜底是每天那次阅读任务启动时也会续期一次。

退出码
------
0  续期成功
1  续期失败（登录态可能已失效）
2  cookie 里连 wr_rt 都没有（抓包不完整）
"""
import logging
import sys

from config import PUSH_METHOD, cookies, headers
from cookie_store import build_store
from log_utils import setup_logging
from push import push
from weread import WereadClient

logger = logging.getLogger(__name__)


def alert(message: str) -> None:
    """尽力告警。推送本身出问题不该盖掉退出码。"""
    try:
        push(message, PUSH_METHOD, is_success=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("告警推送失败：%s", exc)


def main() -> int:
    setup_logging()
    store = build_store()
    client = WereadClient(headers=headers, cookies=cookies, store=store)

    if not client.has("wr_rt"):
        message = "cookie 中缺少 wr_rt，无法长期续期，请重新抓包。"
        logger.error(message)
        alert(message)
        return 2

    if client.renew():
        logger.info("keepalive 成功")
        return 0

    message = "keepalive 续期失败，登录态可能已失效，请重新抓包更新 WXREAD_CURL_BASH。"
    logger.error(message)
    alert(message)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 未预期异常也要留下一条能看懂的告警
        logger.exception("keepalive 异常退出")
        alert(f"keepalive 异常退出：{exc}")
        sys.exit(1)
