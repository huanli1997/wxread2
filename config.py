# config.py 自定义配置,包括阅读次数、推送token的填写
import os
import random
import re
import sys

"""
可修改区域
默认使用本地值如果不存在从环境变量中获取值
"""

# 抓包 curl 里的 -H / -b，兼容单引号（bash）与双引号（Windows「Copy as cURL」）
HEADER_RE = re.compile(r"""-H\s+(['"])([^'"]+?):\s*([^'"]*?)\1""")
COOKIE_B_RE = re.compile(r"""-b\s+(['"])(.*?)\1""")


def parse_read_num(raw, default=40):
    """解析阅读次数，支持单值与区间两种写法。

    '150'       -> 150（固定）
    '115-150'   -> 每次运行在 115~150 之间随机取一个（约 61~80 分钟）
    '115~150'   -> 同上，兼容中文输入法打出的波浪号

    次数到分钟的换算不是 ×0.5：每次实际上报间隔是 30 秒 + 0~3 秒抖动，
    实测折算约 31.8 秒/次，所以 115-150 落在约 61~80 分钟。

    每天随机时长是为了避免"每天刚好卡在同一秒下播"这种机器人特征。
    区间在进程启动时定一次，整个运行过程不再变化。
    非正数一律回退默认值——0 次会让脚本空跑，还会把当天标成「已完成」，
    当天后面的触发就再也不补了。
    """
    raw = (raw or '').strip()
    if not raw:
        return default
    raw = raw.replace('~', '-').replace('—', '-').replace('－', '-')
    if '-' in raw:
        lo, hi = raw.split('-', 1)
        try:
            lo, hi = int(lo), int(hi)
        except ValueError:
            print(f'[config] READ_NUM={raw!r} 无法解析，回退为 {default}', file=sys.stderr)
            return default
        if lo > hi:
            lo, hi = hi, lo
        # 至少 1 次，避免填成 0 或负数导致脚本空跑
        return random.randint(max(lo, 1), max(hi, 1))
    try:
        value = int(raw)
    except ValueError:
        print(f'[config] READ_NUM={raw!r} 无法解析，回退为 {default}', file=sys.stderr)
        return default
    if value <= 0:
        print(f'[config] READ_NUM={raw!r} 不是正数，回退为 {default}', file=sys.stderr)
        return default
    return value


# 阅读次数，默认 40 次 / 约 20 分钟；支持区间写法，如 115-150 表示每天随机约 61~80 分钟
READ_NUM = parse_read_num(os.getenv('READ_NUM'))
# 需要推送时可选，可选 pushplus、wxpusher、telegram、serverchan
PUSH_METHOD = os.getenv('PUSH_METHOD', '')
# pushplus推送时需填
PUSHPLUS_TOKEN = os.getenv("PUSHPLUS_TOKEN", '')
# telegram推送时需填
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", '')
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", '')
# wxpusher推送时需填
WXPUSHER_SPT = os.getenv("WXPUSHER_SPT", '')
# SeverChan推送时需填
SERVERCHAN_SPT = os.getenv("SERVERCHAN_SPT", '')


# read接口的bash命令，本地部署时可对应替换headers、cookies
curl_str = os.getenv('WXREAD_CURL_BASH')

# 本地部署时可以直接把抓包得到的 cookie 填在这里；
# 但有 WXREAD_CURL_BASH 时以它为准（convert 会覆盖本值）。
# 注意：不要把真实 cookie 提交到公开仓库，它等同于你的登录凭证。
cookies = {}

headers = {
    'accept': 'application/json, text/plain, */*',
    'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6,ko;q=0.5',
    'baggage': 'sentry-environment=production,sentry-release=dev-1730698697208,sentry-public_key=ed67ed71f7804a038e898ba54bd66e44,sentry-trace_id=1ff5a0725f8841088b42f97109c45862',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0',
}


# 书籍
book = [
    "36d322f07186022636daa5e","6f932ec05dd9eb6f96f14b9","43f3229071984b9343f04a4","d7732ea0813ab7d58g0184b8",
    "3d03298058a9443d052d409","4fc328a0729350754fc56d4","a743220058a92aa746632c0","140329d0716ce81f140468e",
    "1d9321c0718ff5e11d9afe8","ff132750727dc0f6ff1f7b5","e8532a40719c4eb7e851cbe","9b13257072562b5c9b1c8d6"
]

# 章节
chapter = [
    "ecc32f3013eccbc87e4b62e","a87322c014a87ff679a21ea","e4d32d5015e4da3b7fbb1fa","16732dc0161679091c5aeb1",
    "8f132430178f14e45fce0f7","c9f326d018c9f0f895fb5e4","45c322601945c48cce2e120","d3d322001ad3d9446802347",
    "65132ca01b6512bd43d90e3","c20321001cc20ad4d76f5ae","c51323901dc51ce410c121b","aab325601eaab3238922e53",
    "9bf32f301f9bf31c7ff0a60","c7432af0210c74d97b01b1c","70e32fb021170efdf2eca12","6f4322302126f4922f45dec"
]

"""
建议保留区域|默认读三体，其它书籍自行测试时间是否增加

这里只提供「一次阅读上报」的骨架字段。b / c / rt / ts / rn / sg / ct
都会在 main.build_payload 里按当次时间重算，所以看到的是抓包那天的旧值，
不用手动改（改了也会被覆盖）。
"""
data = {
    "appId": "wb182564874603h266381671",
    "b": "ce032b305a9bc1ce0b0dd2a",
    "c": "7f632b502707f6ffaa6bf2e",
    "ci": 27,
    "co": 389,
    "sm": "19聚会《三体》网友的聚会地点是一处僻静",
    "pr": 74,
    "rt": 15,
    "ts": 1744264311434,
    "rn": 466,
    "sg": "2b2ec618394b99deea35104168b86381da9f8946d4bc234e062fa320155409fb",
    "ct": 1744264311,
    "ps": "4ee326507a65a465g015fae",
    "pc": "aab32e207a65a466g010615",
    "s": "36cc0815"
}


def convert(curl_command):
    """从抓包得到的 curl 命令里提取 headers 与 cookies。

    兼容两种引号（浏览器「Copy as cURL」在 Windows 上是双引号、bash 里是单引号），
    以及 -H 'Cookie: ...' 与 -b '...' 两种 cookie 写法。
    解析不到 cookie 时大声告警——静默变成空 cookie 只会在几十秒后
    以一个看不懂的鉴权错误收场，不如在这里就说清楚。
    """
    headers_temp = {}
    for quote, key, value in HEADER_RE.findall(curl_command):
        headers_temp[key.strip()] = value

    cookie_header = next(
        (v for k, v in headers_temp.items() if k.lower() == 'cookie'), ''
    )
    cookie_b = COOKIE_B_RE.search(curl_command)
    cookie_string = (cookie_b.group(2) if cookie_b else '') or cookie_header

    cookies = {}
    for item in cookie_string.split(';'):
        item = item.strip()
        if '=' in item:
            key, value = item.split('=', 1)
            if key.strip():
                cookies[key.strip()] = value.strip()

    if not cookies:
        print(
            '[config] 没能从 WXREAD_CURL_BASH 里解析出 cookie。\n'
            '         请确认粘贴的是完整的 curl 命令，且包含 '
            "-H 'Cookie: ...' 或 -b '...'。",
            file=sys.stderr,
        )

    # Cookie 只该出现在请求头里（由 session 的 cookie jar 负责），
    # 从 headers 里摘掉，避免发出去两份。
    headers = {k: v for k, v in headers_temp.items() if k.lower() != 'cookie'}
    return headers, cookies


headers, cookies = convert(curl_str) if curl_str else (headers, cookies)
