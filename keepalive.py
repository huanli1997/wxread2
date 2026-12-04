"""只做一件事：续期登录态，把轮换出来的新 cookie 落盘。

什么时候还需要它
----------------
只有 Docker / 服务器模式（scheduler.py）用它——那边是自建 cron，按
KEEPALIVE_HOURS 定时调用本脚本，可靠且开销只有一两个 HTTP 请求。

GitHub Actions 模式**不需要**它：那边由外部定时器每天触发 3 次阅读任务，
其中 2 次走到「今天已读」的分支，会顺手续期（main.py 的 keep_warm），
相当于每 8 小时滑动一次，所以 .github/workflows/keepalive.yml 已删除。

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
