"""每天的阅读任务：续期登录态 → 按 30 秒节奏上报阅读时长 → 记状态 → 推送。

设计要点
--------
1. 一天只读一次。触发来自仓库外的定时器（cron-job.org，每天 3 次），
   靠这里写下的「今天已读」状态让当天后两次秒退。
2. 登录态的轮换（新 wr_skey / 新 wr_rt）由 WereadClient 在每次响应后落盘，
   进程崩了也不丢——这是不掉登录的关键。
3. 「今天已读」的那两次不是纯退出，会顺手续一次期，所以 wr_rt 大约每 8 小时
   滑动一次，不再需要单独的保活任务。
4. 上报节奏 30 秒一次并加抖动；单次 rt 封顶 60 秒，避免间隔异常被判定刷时长。
"""
import logging
import os
import random
import time

from config import READ_NUM, PUSH_METHOD, book, chapter, cookies, data, headers
from cookie_store import build_store
from log_utils import is_interactive, setup_logging
from push import push
from state_store import build_state_store
from weread import AUTH_ERROR_CODES, WereadClient, sign_sg

REQUEST_INTERVAL = 30          # 服务端按 30 秒一段计时
INTERVAL_JITTER = 3            # 固定节奏本身就是机器人特征，加抖动
MAX_RT = 60                    # 单次上报的时长上限，避免异常间隔被判定为刷时长

SYNCKEY_REPAIR_LIMIT = 3       # 连续几次拿不到 synckey 就放弃
SYNCKEY_REPAIR_DELAY = 5
MAX_AUTH_RETRY = 3             # 鉴权失败最多续期重试几轮，防止死循环
AUTH_RETRY_DELAY = 3
MAX_NET_RETRY = 3              # 网络类失败（超时 / 5xx）的容忍次数，超过才终止
NET_RETRY_DELAY = 3

# CI 里 stdout 不是 tty，逐行刷 150+ 行进度没意义，每 10 次打一行就够
PROGRESS_EVERY = 1 if is_interactive() else 10

# 外部定时器每天触发 3 次，靠这个开关防止同一天读多遍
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
    """按当前时间生成一次上报体（s / sg 由客户端计算）。"""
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
    """记错误 + 尽力告警 + 以非 0 退出。推送失败不能盖掉真正的原因。"""
    logger.error(message)
    try:
        push(message, PUSH_METHOD, is_success=False)
    except Exception as exc:  # noqa: BLE001 推送是附属动作，任何异常都不该影响退出
        logger.warning("告警推送失败（不影响退出码）：%s", exc)
    raise RuntimeError(message)


def keep_warm(client) -> None:
    """今天已经读过的那次不阅读，但顺手续一次期。

    外部定时器每天固定触发 3 次，其中 2 次会走到「今天就跳过」这条路。在这里
    续期，wr_rt 就大约每 8 小时滑动一次，不需要再单独维护一个保活任务。
    失败只记日志：登录态真失效时，下一次正式阅读会报警，不必在这里重复打扰。
    """
    try:
        if client.renew():
            logger.info("顺带续期完成（本次不阅读）")
        else:
            logger.warning("顺带续期未成功，等下一次正式阅读再处理")
    except Exception as exc:  # noqa: BLE001 续期是附属动作，不该改变退出码
        logger.warning("顺带续期异常（不影响退出码）：%s", exc)


def main() -> int:
    cookie_backend = build_store()
    state = build_state_store(cookie_backend)
    started_on = beijing_date()      # 日期按「开始」算，跨零点跑完不会记到第二天
    started_at = beijing_now()

    client = WereadClient(headers=headers, cookies=cookies, store=cookie_backend)

    if not client.has("wr_rt"):
        logger.warning(
            "cookie 里没有 wr_rt，长期续期会失效。请重新抓包并确认包含 wr_rt / wr_fp。"
        )

    # 一天只读一次。外部定时器一天点 3 次，后两次进来看到「今天已读」就退出，
    # 退出前顺手把登录态续上（见 keep_warm），这也是保活任务被去掉的原因。
    if SKIP_IF_DONE:
        prev = state.already_done(started_on)
        if prev:
            logger.info(
                "今天（%s）已经读过 %s 分钟（完成于 %s），本次跳过。"
                "（如确需重跑，设 SKIP_IF_DONE=0）",
                started_on,
                prev.get("minutes", "?"),
                prev.get("finished_at", "?"),
            )
            keep_warm(client)
            return 0
        last = state.last()
        if last.get("date"):
            logger.info(
                "运行状态：上次完成于 %s（%s 分钟），今天（%s）还没读过",
                last.get("date"),
                last.get("minutes", "?"),
                started_on,
            )

    # 启动先续期一次：wr_skey 只有约 2 小时有效，抓包那份基本必然已过期。
    # 续期失败不代表会话已死，继续用现有 cookie 试一次阅读再判断。
    if client.renew():
        logger.info("启动续期完成")
    else:
        logger.warning("启动续期未成功，尝试直接用现有 cookie 阅读")

    logger.info("本次计划阅读 %d 次（约 %.1f 分钟）。", READ_NUM, READ_NUM * 0.5)

    index = 1
    read_seconds = 0
    last_time = int(time.time()) - REQUEST_INTERVAL
    sync_attempts = 0
    auth_attempts = 0
    net_attempts = 0

    while index <= READ_NUM:
        payload = build_payload(data, last_time)
        if index == 1 or index % PROGRESS_EVERY == 0 or index == READ_NUM:
            refresh_print(
                f"阅读进度: 第 {index}/{READ_NUM} 次，已完成 {read_seconds / 60:.1f} 分钟"
            )

        res, err_code, status = client.read(payload)

        if res is None:
            # 网络抖动（超时 / 5xx）不该毁掉一整天：退避后重试同一段
            net_attempts += 1
            if net_attempts > MAX_NET_RETRY:
                fatal(f"read 连续 {MAX_NET_RETRY} 次网络失败（HTTP {status}），终止运行。")
            logger.warning(
                "read 网络失败（HTTP %s），%d 秒后重试（%d/%d）",
                status,
                NET_RETRY_DELAY * net_attempts,
                net_attempts,
                MAX_NET_RETRY,
            )
            time.sleep(NET_RETRY_DELAY * net_attempts)
            last_time = int(time.time())
            continue
        net_attempts = 0

        if res.get("succ"):
            # 成功：服务端会回 synckey，没有 synckey 说明这次没被计入
            if res.get("synckey"):
                sync_attempts = 0
                auth_attempts = 0
                last_time = payload["ct"]
                read_seconds += payload["rt"]
                index += 1
                if index <= READ_NUM:  # 最后一次不必再等 30 秒
                    time.sleep(REQUEST_INTERVAL + random.uniform(0, INTERVAL_JITTER))
            else:
                sync_attempts += 1
                if sync_attempts > SYNCKEY_REPAIR_LIMIT:
                    fatal(f"连续 {SYNCKEY_REPAIR_LIMIT} 次未恢复 synckey，终止运行。")
                logger.warning(
                    "未拿到 synckey，尝试修复（%d/%d）", sync_attempts, SYNCKEY_REPAIR_LIMIT
                )
                client.fix_synckey(book_id="3300060341")
                time.sleep(SYNCKEY_REPAIR_DELAY)
            continue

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
        time.sleep(AUTH_RETRY_DELAY)
        if not client.renew():
            fatal("续期失败，登录态已失效，请重新抓包更新 WXREAD_CURL_BASH。")
        # 失败那一段不追认，从当前时间重新计时
        last_time = int(time.time())

    minutes = round(read_seconds / 60, 1)
    finished_at = beijing_now()
    logger.info("阅读脚本已完成，共 %.1f 分钟（%d 次上报）。", minutes, index - 1)

    # 先记「今天已完成」再推送：推送失败不该导致当天后面的触发又补读一遍。
    # 日期用开始时刻的，深夜跑完跨过零点也不会把明天的名额占掉。
    state.save(
        {
            "date": started_on,
            "status": "ok",
            "minutes": f"{minutes:.1f}",
            "read_num": str(index - 1),
            "started_at": started_at,
            "finished_at": finished_at,
        }
    )

    if PUSH_METHOD not in (None, ""):
        message = (
            f"**微信读书自动阅读完成**\n\n"
            f"- 阅读时长：{minutes} 分钟\n"
            f"- 上报次数：{index - 1} 次\n"
            f"- 开始时间：{started_at}（北京时间）\n"
            f"- 完成时间：{finished_at}（北京时间）"
        )
        push(message, PUSH_METHOD, is_success=True)
    else:
        logger.info("未配置推送渠道，跳过推送。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
