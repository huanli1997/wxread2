# main.py 主逻辑：拼接字段、按 30 秒节奏上报阅读时长
import logging
import os
import random
import time

from config import READ_NUM, PUSH_METHOD, book, chapter, cookies, data, headers
from cookie_store import build_store
from log_utils import setup_logging
from push import push
from state_store import build_state_store
from weread import AUTH_ERROR_CODES, WereadClient, sign_sg

REQUEST_INTERVAL = 30          # 服务端按 30 秒一段计时
INTERVAL_JITTER = 3            # 固定节奏本身就是机器人特征，加抖动
SYNCKEY_REPAIR_LIMIT = 3
SYNCKEY_REPAIR_DELAY = 5
MAX_AUTH_RETRY = 3             # 鉴权失败最多重试几轮，防止死循环
MAX_RT = 60                    # 单次上报的时长上限，避免异常间隔被判定为刷时长
# deploy.yml 有两条 cron 槽位互为兜底，靠这个开关防止同一天读两遍
SKIP_IF_DONE = (os.getenv("SKIP_IF_DONE") or "1").strip().lower() not in ("0", "false", "no")

refresh_print = setup_logging()
logger = logging.getLogger(__name__)


def beijing_now(fmt: str = "%Y-%m-%d %H:%M") -> str:
    """北京时间。用 gmtime + 8 小时，而不是 localtime——
    后者在本地已处于 UTC+8 的机器上会被二次偏移，得到错误时刻。
    """
    return time.strftime(fmt, time.gmtime(time.time() + 8 * 3600))


def beijing_date() -> str:
    """按北京时间取日期。GitHub runner 是 UTC，直接用 date 会错开 8 小时。"""
    return beijing_now("%Y-%m-%d")


def build_payload(base: dict, last_time: int) -> dict:
    """按当前时间生成一次上报体（s 由客户端计算）。"""
    now = int(time.time())
    payload = dict(base)
    payload.pop("s", None)
    payload["b"] = random.choice(book)
    payload["c"] = random.choice(chapter)
    payload["ct"] = now
    payload["rt"] = min(max(now - last_time, 1), MAX_RT)
    payload["ts"] = int(now * 1000) + random.randint(0, 999)
    payload["rn"] = random.randint(0, 1000)
    payload["sg"] = sign_sg(payload["ts"], payload["rn"])
    return payload


def fatal(message: str) -> None:
    logger.error(message)
    push(message, PUSH_METHOD, is_success=False)
    raise RuntimeError(message)


def main() -> int:
    cookie_backend = build_store()
    state = build_state_store(cookie_backend)
    today = beijing_date()

    # 第一条 cron 丢了还有第二条，但两条都跑成时会读两遍。
    # 所以进正文之前先看状态：今天已经完成过就直接退出（不推送，避免重复打扰）。
    if SKIP_IF_DONE:
        prev = state.load()
        if prev.get("date") == today and prev.get("status") == "ok":
            logger.info(
                "今天（%s）已经读过 %s 分钟，本次跳过。"
                "（如确需重跑，设 SKIP_IF_DONE=0）",
                today,
                prev.get("minutes", "?"),
            )
            return 0
        if prev.get("date"):
            logger.info("运行状态：上次完成于 %s，今天（%s）还没读过", prev["date"], today)

    client = WereadClient(headers=headers, cookies=cookies, store=cookie_backend)

    if not client.has("wr_rt"):
        logger.warning(
            "cookie 里没有 wr_rt，长期续期会失效。请重新抓包并确认包含 wr_rt / wr_fp。"
        )

    # 启动先续期一次：wr_skey 只有约 2 小时有效，抓包那份基本必然已过期。
    # 续期失败不代表会话已死，继续用现有 cookie 试一次阅读再判断。
    if client.renew():
        logger.info("启动续期完成")
    else:
        logger.warning("启动续期未成功，尝试直接用现有 cookie 阅读")

    logger.info("本次计划阅读 %d 次（约 %.1f 分钟）。", READ_NUM, READ_NUM * 0.5)
    index = 1
    last_time = int(time.time()) - REQUEST_INTERVAL
    sync_attempts = 0
    auth_attempts = 0

    while index <= READ_NUM:
        payload = build_payload(data, last_time)
        refresh_print(
            f"阅读进度: 第 {index}/{READ_NUM} 次，已完成 {(index - 1) * 0.5:.1f} 分钟"
        )

        res, err_code, status = client.read(payload)

        if res is None:
            fatal(f"read 请求失败（HTTP {status}），终止运行。")

        if res.get("succ"):
            # 成功：服务端会回 synckey，没有 synckey 说明这次没被计入
            if res.get("synckey"):
                sync_attempts = 0
                auth_attempts = 0
                last_time = payload["ct"]
                index += 1
            else:
                sync_attempts += 1
                if sync_attempts > SYNCKEY_REPAIR_LIMIT:
                    fatal(f"连续 {SYNCKEY_REPAIR_LIMIT} 次未恢复 synckey，终止运行。")
                logger.warning("未拿到 synckey，尝试修复（%d/%d）", sync_attempts, SYNCKEY_REPAIR_LIMIT)
                client.fix_synckey(book_id="3300060341")
                time.sleep(SYNCKEY_REPAIR_DELAY)
                continue
        else:
            logger.warning(
                "read 返回异常：HTTP %s，errCode=%s，errMsg=%s",
                status,
                err_code,
                res.get("errMsg"),
            )
            if err_code in AUTH_ERROR_CODES:
                logger.warning("命中鉴权错误码 %s，先续期再重试", err_code)
            else:
                logger.warning("未识别为鉴权错误，仍尝试续期一次")

            auth_attempts += 1
            if auth_attempts > MAX_AUTH_RETRY:
                fatal(
                    f"续期 {MAX_AUTH_RETRY} 次仍无法恢复登录态（errCode={err_code}），"
                    "请重新抓包更新 WXREAD_CURL_BASH。"
                )
            if not client.renew():
                fatal("续期失败，登录态已失效，请重新抓包更新 WXREAD_CURL_BASH。")
            # 失败那一段不追认，从当前时间重新计时
            last_time = int(time.time())
            continue

        time.sleep(REQUEST_INTERVAL + random.uniform(0, INTERVAL_JITTER))

    minutes = (index - 1) * 0.5
    stamp = beijing_now()
    logger.info("阅读脚本已完成，共 %s 分钟。", minutes)

    # 先记「今天已完成」再推送：推送失败不该导致第二条 cron 又补读一遍。
    # 用完成时刻的日期，跨零点结束时算到新的一天。
    state.save(
        {
            "date": beijing_date(),
            "status": "ok",
            "minutes": str(minutes),
            "read_num": str(index - 1),
            "finished_at": stamp,
        }
    )

    if PUSH_METHOD not in (None, ""):
        message = (
            f"**微信读书自动阅读完成**\n\n"
            f"- 阅读时长：{minutes} 分钟\n"
            f"- 上报次数：{index - 1} 次\n"
            f"- 完成时间：{stamp}（北京时间）"
        )
        push(message, PUSH_METHOD, is_success=True)
    else:
        logger.info("未配置推送渠道，跳过推送。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
