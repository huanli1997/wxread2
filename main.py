# main.py 主逻辑：拼接字段、按 30 秒节奏上报阅读时长
import logging
import random
import time

from config import READ_NUM, PUSH_METHOD, book, chapter, cookies, data, headers
from cookie_store import build_store
from log_utils import setup_logging
from push import push
from weread import AUTH_ERROR_CODES, WereadClient, sign_sg

REQUEST_INTERVAL = 30          # 服务端按 30 秒一段计时
INTERVAL_JITTER = 3            # 固定节奏本身就是机器人特征，加抖动
SYNCKEY_REPAIR_LIMIT = 3
SYNCKEY_REPAIR_DELAY = 5
MAX_AUTH_RETRY = 3             # 鉴权失败最多重试几轮，防止死循环
MAX_RT = 60                    # 单次上报的时长上限，避免异常间隔被判定为刷时长

refresh_print = setup_logging()
logger = logging.getLogger(__name__)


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
    client = WereadClient(headers=headers, cookies=cookies, store=build_store())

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
    logger.info("阅读脚本已完成，共 %s 分钟。", minutes)

    if PUSH_METHOD not in (None, ""):
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 8 * 3600))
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
