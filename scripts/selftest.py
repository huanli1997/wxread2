"""离线自检：不联网、不碰真实登录态，只验证纯函数与去重逻辑。

    python scripts/selftest.py

改动 config / main / state_store 之后跑一遍，能挡住大部分低级错误。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# state_store 在 import 时就读取 STATE_FILE，所以必须先设再导入
_TMP = tempfile.mkdtemp(prefix="wxread-selftest-")
os.environ["STATE_FILE"] = os.path.join(_TMP, "state.json")
os.environ.pop("WXREAD_CURL_BASH", None)
os.environ["PUSH_METHOD"] = ""

import config  # noqa: E402
import main  # noqa: E402
from cookie_store import FileCookieStore  # noqa: E402
from state_store import build_state_store  # noqa: E402
from weread import cal_hash, sign_sg  # noqa: E402

FAILED = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILED.append(name)


def test_parse_read_num():
    print("[parse_read_num]")
    check("单值 120", config.parse_read_num("120") == 120)
    check("区间 120-160", 120 <= config.parse_read_num("120-160") <= 160)
    check("区间反写 160-120", 120 <= config.parse_read_num("160-120") <= 160)
    check("中文波浪号 120~160", 120 <= config.parse_read_num("120~160") <= 160)
    check("前后空格", config.parse_read_num("  120-160 ") >= 120)
    check("0 回退默认值", config.parse_read_num("0") == 40)
    check("负数回退默认值", config.parse_read_num("-5") == 40)
    check("非法串回退默认值", config.parse_read_num("abc") == 40)
    check("空值回退默认值", config.parse_read_num("") == 40)


def test_convert():
    print("[convert]")
    single = (
        "curl 'https://weread.qq.com/web/book/read' "
        "-H 'accept: application/json, text/plain, */*' "
        "-H 'Cookie: wr_vid=44930102; wr_skey=s3xW; wr_rt=web%40abc'"
    )
    headers, cookies = config.convert(single)
    check("单引号：解析出 3 个 cookie", len(cookies) == 3, cookies)
    check("单引号：wr_skey 值正确", cookies.get("wr_skey") == "s3xW")
    check("单引号：headers 里没有 cookie", "cookie" not in {k.lower() for k in headers})
    check("单引号：保留了 accept", "accept" in headers)

    double = (
        'curl "https://weread.qq.com/web/book/read" '
        '-H "accept: application/json" '
        '-b "wr_vid=1; wr_skey=abc"'
    )
    _, cookies2 = config.convert(double)
    check("双引号 + -b：解析出 2 个 cookie", len(cookies2) == 2, cookies2)

    check("空命令不抛异常", config.convert("")[1] == {})


def test_sign():
    print("[签名]")
    check("sign_sg 稳定", sign_sg(1700000000000, 123) == sign_sg(1700000000000, 123))
    check("sign_sg 长度 64", len(sign_sg(1, 2)) == 64)
    h = cal_hash("a=1&b=2")
    check("cal_hash 是十六进制", all(c in "0123456789abcdef" for c in h), h)


def test_build_payload():
    print("[build_payload]")
    now = int(__import__("time").time())
    fresh = main.build_payload(config.data, now - 30)
    check("rt 约等于 30", 28 <= fresh["rt"] <= 32, fresh["rt"])
    check("s 被清掉由 client 重算", "s" not in fresh)
    check("sg 已生成", len(fresh["sg"]) == 64)
    check("ct 是当前时间", abs(fresh["ct"] - now) <= 2)

    stale = main.build_payload(config.data, now - 9999)
    check("rt 封顶 60", stale["rt"] == 60, stale["rt"])
    future = main.build_payload(config.data, now + 9999)
    check("rt 不会为 0 或负数", future["rt"] >= 1, future["rt"])


def test_state_dedup():
    print("[状态去重]")
    backend = FileCookieStore(os.path.join(_TMP, "cookies.json"))
    state = build_state_store(backend)

    check("全新状态没有记录", state.already_done("2026-12-03") is None)

    state.save({"date": "2026-12-03", "status": "ok", "minutes": "69.0"})
    done = state.already_done("2026-12-03")
    check("当天已读能识别", bool(done) and done["minutes"] == "69.0")
    check("换一天不算已读", state.already_done("2026-12-04") is None)

    state.save({"date": "2026-12-04", "status": "failed"})
    check("failed 不算已完成（后续槽位可补跑）", state.already_done("2026-12-04") is None)


def test_beijing_time():
    print("[时间]")
    date = main.beijing_date()
    check("日期格式 YYYY-MM-DD", len(date) == 10 and date[4] == "-" and date[7] == "-", date)


def main_entry():
    test_parse_read_num()
    test_convert()
    test_sign()
    test_build_payload()
    test_state_dedup()
    test_beijing_time()
    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{', '.join(FAILED)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_entry())
