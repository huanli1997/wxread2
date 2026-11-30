import logging
import os
import subprocess
import sys
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

APP_DIR = os.path.dirname(os.path.abspath(__file__))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)


def run_script(script: str, label: str) -> None:
    logging.info("开始执行%s...", label)
    try:
        subprocess.run([sys.executable, script], cwd=APP_DIR, check=True)
        logging.info("%s执行成功。", label)
    except subprocess.CalledProcessError as exc:
        logging.error("%s执行失败，退出码：%s", label, exc.returncode)
    except Exception as exc:  # noqa: BLE001 定时任务里兜底，不让异常杀死调度器
        logging.error("运行%s时发生异常: %s", label, exc)


def parse_cron(expression: str, timezone: str) -> CronTrigger:
    fields = expression.strip().split()
    if len(fields) != 5:
        raise ValueError(f"无效的 cron 表达式，必须包含 5 个字段: {expression}")
    return CronTrigger(
        minute=fields[0],
        hour=fields[1],
        day=fields[2],
        month=fields[3],
        day_of_week=fields[4],
        timezone=timezone,
    )


if __name__ == "__main__":
    cron_schedule = os.getenv("CRON_SCHEDULE", "0 1 * * *")
    timezone = os.getenv("TZ", "Asia/Shanghai")
    keepalive_hours = int(os.getenv("KEEPALIVE_HOURS") or 6)

    logging.info("使用时区: %s", timezone)
    logging.info("阅读任务定时规则 (CRON_SCHEDULE): %s", cron_schedule)
    logging.info("登录态保活间隔: 每 %s 小时", keepalive_hours)

    try:
        trigger = parse_cron(cron_schedule, timezone)

        scheduler = BlockingScheduler()
        scheduler.add_job(run_script, trigger, args=["main.py", "定时阅读任务"])

        # 独立保活：wr_rt 的滑动窗口需要被规律地续期，不能只依赖每天一次的阅读任务
        scheduler.add_job(
            run_script,
            IntervalTrigger(hours=keepalive_hours, timezone=timezone),
            args=["keepalive.py", "登录态保活任务"],
        )

        next_run = trigger.get_next_fire_time(None, datetime.now(trigger.timezone))
        logging.info("调度器已启动。下一次阅读任务: %s", next_run)
        scheduler.start()
    except Exception as exc:  # noqa: BLE001
        logging.critical("启动调度器失败: %s", exc)
        sys.exit(1)
