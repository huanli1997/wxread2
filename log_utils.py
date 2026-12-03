"""日志与进度输出。

GitHub Actions / Docker 的 stdout 可能不是 tty：
- 是 tty 时用 \\r 原地刷新进度行，屏幕干净
- 不是 tty 时退化成逐行输出（否则日志会糊成一坨）
"""
import logging
import os
import sys

INTERACTIVE = sys.stdout.isatty()


def is_interactive() -> bool:
    """供调用方决定进度的输出频率：交互式每次都刷，CI 里每 N 次打一行。"""
    return INTERACTIVE


def setup_logging(width=120):
    """配置根 logger，返回进度打印函数。"""
    active = False

    def clear():
        nonlocal active
        if not active or not INTERACTIVE:
            return
        print("\r" + " " * width + "\r", end="", flush=True)
        active = False

    def refresh_print(message):
        nonlocal active
        if not INTERACTIVE:
            print(message, flush=True)
            return
        active = True
        print(f"\r{message:<{width}}", end="", flush=True)

    class RefreshSafeHandler(logging.Handler):
        """写日志前先清掉进度行，避免日志被截断在进度文字中间。"""

        def emit(self, record):
            clear()
            message = self.format(record)
            stream = sys.stderr if record.levelno >= logging.WARNING else sys.stdout
            stream.write(message + "\n")
            stream.flush()

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

    handler = RefreshSafeHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)-8s - %(message)s"))
    root_logger.addHandler(handler)
    return refresh_print
