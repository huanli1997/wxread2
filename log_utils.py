import logging
import os
import sys


def setup_logging(width=120):
    """统一的日志/进度输出。

    CI（GitHub Actions）里 stdout 不是 tty，用 \\r 原地刷新会把日志糊成一坨，
    这种情况退化成逐行输出。
    """
    interactive = sys.stdout.isatty()
    active = False

    def clear():
        nonlocal active
        if not active or not interactive:
            return
        print("\r" + " " * width + "\r", end="", flush=True)
        active = False

    def refresh_print(message):
        nonlocal active
        if not interactive:
            print(message, flush=True)
            return
        active = True
        print(f"\r{message:<{width}}", end="", flush=True)

    class RefreshSafeHandler(logging.Handler):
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
