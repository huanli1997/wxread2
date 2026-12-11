# wxread2

微信读书自动阅读（时长 / 挑战赛保活）脚本 v2。

在 [findmover/wxread](https://github.com/findmover/wxread) 基础上重做了**登录态管理**，目标是「抓一次包，之后不用再管」。

> 仅供个人学习研究，请遵守微信读书用户协议，风险自负。

---

## 它做什么

每天跑一次：**续期登录态 → 按 30 秒节奏上报阅读时长 → 记录状态 → 推送通知**。

时长每天随机（默认 60~80 分钟），避免每天在同一秒停下的机器人特征。

脚本不关心自己是被谁唤醒的：每次启动先看状态文件，今天读过了就直接退出（退出前顺手续一次期）。

---

## 关键实现

### 1. 登录态：为什么要落盘

微信读书 Web 端的四个关键 cookie：

| Cookie | 作用 | 生命周期 |
| --- | --- | --- |
| `wr_vid` | 用户 ID | 长期 |
| `wr_rt` | refresh token，续期接口真正认的凭证 | 长期，**滑动续期，服务端会轮换** |
| `wr_skey` | access token | 约 1.5~2 小时 |
| `wr_fp` | 设备指纹 | 决定多端会话是否互踢 |

`wr_skey` 两小时就失效，靠 `wr_rt` 换新的；而 `wr_rt` 本身是滑动的，每次续期服务端可能轮换出一个新值。

**只要把轮换出来的新值接住并写盘，这套会话就能一直用下去。** 反过来，丢掉它就等于让 `wr_rt` 永远停在抓包那天，绝对有效期一到就表现成「登录掉了」——这也是 v1 跑一两周就要重新抓包的原因。

实现（`weread.py`）：

- 用 `requests.Session` 承载 cookie，响应里的 `Set-Cookie` 由 requests 自动合并；
- 每个请求之后调 `_sync_cookies()`，与上一次快照比对 `wr_skey` / `wr_rt` / `wr_fp` / `wr_vid`，有变化立刻写回后端；
- 日志只输出变化的名字（`登录态已更新：wr_skey, wr_rt`），不打印值。

### 2. 登录态存在哪

`cookie_store.py` 提供四种后端，`build_store()` 按顺序自动判断：

| 后端 | 适用场景 | 选中条件 |
| --- | --- | --- |
| `gist` | 公开仓库（推荐） | 配了 `GH_GIST_ID` |
| `branch` | 私有仓库 | Actions 环境 + 未配 Gist |
| `file` | 本地 / Docker | 其它情况 |
| `none` | 只调试 | `COOKIE_STORE=none` |

写入是「读 → 合并 → 整体覆盖」，先写临时文件再原子替换，容器被杀不会留下半截 JSON。

公开仓库不要用 `branch`——那等于把 cookie 贴在首页；`RepoBranchCookieStore` 也会主动拒绝在公开仓库写入。

### 3. 续期

`WereadClient.renew()` 打 `/web/login/renewal`，请求体有三个变体依次尝试（服务端对这个字段比较挑）。

成功判定是 **HTTP 200 + `succ=1` + 没有鉴权错误码**，不要求一定返回新 cookie：当前 `wr_skey` 还没过期时服务端会返回 `succ=1` 但不轮换，同样算成功。只有明确失败时才不写盘，避免把一套坏凭证覆盖上去。

三个续期时机：

| 时机 | 位置 | 作用 |
| --- | --- | --- |
| 每次运行启动 | `main.py` | 保证接下来 60~80 分钟用的是有效 `wr_skey` |
| 当天已读、本次跳过 | `keep_warm()` | 让「空跑」那次也起到保活作用 |
| 阅读中撞上鉴权错误 | 重试分支 | 续期一次再重试，最多 3 轮 |

因为「跳过」也会续期，所以 Actions 模式不需要单独的保活任务；`keepalive.py` 只留给 Docker 模式的调度器。

### 4. 阅读上报

主循环在 `main.py`。一次运行 = N 次上报，间隔 **30 秒 + 0~3 秒随机抖动**。

每次上报的字段由 `build_payload()` 重算，`config.py` 里的旧值只是骨架：

| 字段 | 说明 |
| --- | --- |
| `b` / `c` | 书籍 id / 章节 id |
| `ct` | 本次上报时间戳（秒） |
| `rt` | 本次阅读时长，取距上次上报的秒数，限制在 1~60 |
| `ts` / `rn` | 毫秒时间戳 / 随机数 |
| `sg` | `sha256(ts + rn + 盐)` |

三条容错规则：

- **有 `synckey` 才算计入**。返回 `succ=1` 但没有 `synckey`，说明这段没被记账，会调 `fix_synckey()` 修一次再重试（最多 3 次）。
- **网络类失败**（超时 / 5xx / 429）单独退避重试，最多 3 次，一次抖动不会毁掉整天。
- **鉴权类失败**（`-2010` / `-2012` / `-2013` / `-2041`）走续期重试，3 轮仍不恢复就报错并推送。

最后一次上报后不再等 30 秒，直接收尾。

> 时长换算：`rt` 取真实间隔，所以实际比「次数 × 30 秒」略长（实测每次 31.7~32.0 秒）。当前用 `READ_NUM=115-150`，对应 **约 61~80 分钟**；若填 `120-160` 会跑到 64~85 分钟。

### 5. 一天只读一次

`state_store.py` 复用 cookie 的存储后端，记一笔「今天读了多少」：

```json
{"cookies": {
  "date": "2026-12-08",
  "status": "ok",
  "minutes": "84.2",
  "read_num": "159",
  "started_at": "2026-12-08 01:37",
  "finished_at": "2026-12-08 03:01"
}}
```

- `date` 取**开始时刻**的北京时间，深夜跑完跨过零点也不会占掉第二天的名额；
- 只有 `status=ok` 才算完成，失败那次不留记录，后面的触发才有机会补跑；
- 先写状态再推送，推送失败不会导致当天被重读；
- 想强制重跑：`SKIP_IF_DONE=0`。

---

## 部署

### 第 0 步：抓包

三种部署方式都需要这一步。

1. 浏览器打开 [weread.qq.com](https://weread.qq.com/) 登录，随便翻几页书；
2. F12 → Network → 找 `https://weread.qq.com/web/book/read` → 右键 → **Copy as cURL (bash)**；
3. 确认 cookie 里**同时有 `wr_rt` 和 `wr_fp`**。缺 `wr_rt` 无法长期续期，缺 `wr_fp` 容易被其他端顶掉。

### 方式一：GitHub Actions

runner 每次都是干净环境，登录态必须存在仓库外。选哪种取决于仓库可见性：

| 仓库 | 存储方式 | 额外需要 |
| --- | --- | --- |
| **公开** | 私有 Gist | 一个只有 `gist` 权限的 PAT |
| **私有** | 仓库 `state` 分支 | 无，用 workflow 自带的 `GITHUB_TOKEN` |

以**公开仓库 + Gist** 为例：

1. 建一个 **secret Gist**（<https://gist.github.com/>），文件名 `wxread_cookies.json`，内容 `{"cookies": {}}`。URL 末尾那串 32 位十六进制就是 `GH_GIST_ID`。
2. 生成一个**只勾 `gist`** 的 PAT → `GH_GIST_TOKEN`。
3. **Settings → Secrets and variables → Actions → Secrets**：

   | 名字 | 值 |
   | --- | --- |
   | `WXREAD_CURL_BASH` | 第 0 步的 curl 全文 |
   | `GH_GIST_ID` | 第 1 步的 32 位 id |
   | `GH_GIST_TOKEN` | 第 2 步的 PAT |

4. 同一页面的 **Variables** 里加 `READ_NUM`（例如 `115-150`）。
5. 在 Actions 页面启用 workflow，手动 Run workflow 跑一次验证。
6. 配外部定时器（见「触发」一节），否则 GitHub 的定时任务可能整天不跑。

### 方式二：Docker / 服务器（最稳）

```yaml
services:
  wxread2:
    build: .
    container_name: wxread2
    restart: unless-stopped
    volumes:
      - ./data:/app/data        # 登录态在这里，务必持久化
    environment:
      TZ: "Asia/Shanghai"
      READ_NUM: 115-150
      WXREAD_CURL_BASH: |
        curl 'https://weread.qq.com/web/book/read' \
        -H 'accept: application/json, text/plain, */*' \
        .....
      CRON_SCHEDULE: "37 1 * * *"   # 北京时间每天 01:37
      KEEPALIVE_HOURS: 6
      PUSH_METHOD: ""
```

```bash
docker compose up -d --build
docker compose logs -f
```

容器内由 `scheduler.py` 调度：`CRON_SCHEDULE` 跑阅读，`KEEPALIVE_HOURS` 跑续期。**有常开的机器优先用这个方式**——自己的 cron 不会丢任务，也没有机房 IP 频繁变化的问题。

### 方式三：本地手动

```bash
pip install -r requirements.txt
export WXREAD_CURL_BASH="..."   # 或直接改 config.py 里的 cookies
python keepalive.py             # 先验证续期
python main.py                  # 再跑阅读
```

---

## 触发

GitHub 自己的 `schedule` 在低活跃仓库上是「尽力而为」：实测延迟几小时到十几小时，偶尔整次丢弃。所以**主力触发放在仓库外**，仓库内的 cron 只当兜底。

| 层 | 来源 | 时间（北京） | 作用 |
| --- | --- | --- | --- |
| 主 | cron-job.org | 01:37 / 17:37 | 每天点两次「运行」按钮 |
| 兜底 | `.github/workflows/deploy.yml` | 05:37（`37 21 * * *`） | 外部定时器全挂时的一次机会 |

一天总共 3 次触发，只有 01:37 那次真读，另外两次约 25 秒退出。

> 兜底 cron 的**实际落地时间不稳定**，实测一直在往后漂：12-07 是 10:51，12-08 15:16，12-09 14:06，12-10 17:57，延迟从 +5 小时涨到 +12 小时。所以它只保证「当天还有一次机会」，不代表上午就能补上——真正的准时性由 cron-job.org 负责。

cron-job.org 建一条任务即可（免费，最小间隔 1 分钟）：

```
URL      https://api.github.com/repos/<owner>/<repo>/actions/workflows/deploy.yml/dispatches
Method   POST
Body     {"ref":"main"}

Headers  Authorization: Bearer github_pat_xxx
         Accept: application/vnd.github+json
         Content-Type: application/json

时区     Asia/Shanghai       ← 默认是 UTC，必须改，否则差 8 小时
排程     37 1,17 * * *
```

PAT 用 **fine-grained**，只勾这一个仓库、只给 `Actions: Read and write`。泄露后别人最多能触发/查看工作流，改不了代码、碰不到 Gist 里的登录态。

执行历史里出现 **`HTTP 204`** 就是触发成功（204 = 已受理）。

唯一需要人管的是 **PAT 到期**（最长 1 年）：过期后 cron-job.org 会开始记失败，连续 25 次自动停用任务并发邮件——收到那封邮件就是该换 token 了。

---

## 配置说明

### 运行参数

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WXREAD_CURL_BASH` | 无 | 抓包的 curl。**仅首次作为种子**，之后以持久化的 cookie 为准 |
| `READ_NUM` | `40` | 上报次数。约每次 32 秒：`115-150` ≈ 61~80 分钟；也支持 `120` 这种定值 |
| `SKIP_IF_DONE` | `1` | 当天已完成则跳过；设 `0` 强制重跑 |
| `LOG_LEVEL` | `INFO` | 改 `DEBUG` 可看完整请求体 |

### 存储

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `COOKIE_STORE` | 自动 | `gist` / `branch` / `file` / `none`，不填按 `GH_GIST_ID` → Actions 的 `branch` → `file` 判断 |
| `GH_GIST_ID` / `GH_GIST_TOKEN` | 无 | Gist 后端参数，公开仓库必填 |
| `COOKIE_FILE` | `./data/cookies.json` | `file` 后端的落盘路径 |
| `STATE_FILE` | `./data/state.json` | `file` 后端的状态文件 |
| `STATE_BRANCH` | `state` | `branch` 后端的分支名 |
| `GH_STATE_TOKEN` | 无 | 覆盖 `branch` 后端用的 token，默认用 `GITHUB_TOKEN` |

### 推送

| `PUSH_METHOD` | 需要的变量 | 备注 |
| --- | --- | --- |
| `pushplus` | `PUSHPLUS_TOKEN` | |
| `serverchan` | `SERVERCHAN_SPT` | 自动识别 Turbo（`SCT***`）与 Server酱³（`sctp***`） |
| `telegram` | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` | |
| `wxpusher` | `WXPUSHER_SPT` | |

不填 `PUSH_METHOD` 就不推送。成功时推一条时长摘要，失败时推错误原因。

### 容器模式

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CRON_SCHEDULE` | `0 1 * * *` | 阅读任务 cron |
| `KEEPALIVE_HOURS` | `6` | 续期间隔。Actions 模式靠「跳过时顺带续期」，用不到它 |

---

## 自检

改完代码不用连真实账号：

```bash
python scripts/selftest.py
```

覆盖 `READ_NUM` 七种写法、curl 解析（单/双引号、`-H Cookie` 与 `-b`）、签名稳定性、上报体生成（`rt` 封顶、不为负、`s` 被清）、状态去重（当天已读 / 换天不算 / failed 不算）。

---

## 排障

**掉登录**——看日志里这两行：

- `登录态已更新：wr_skey` / `wr_skey, wr_rt` → 续期正常，轮换接住了；
- `续期未生效：HTTP 200，succ=0，errCode=xxx` → `wr_rt` 被服务端拒绝，需要重新抓包。

| errCode | 含义 | 处理 |
| --- | --- | --- |
| `-2010` | 用户不存在 / 缺 `wr_skey` | 重新抓包 |
| `-2012` | 登录超时（多被另一端顶掉） | 检查 `wr_fp` 是否稳定，重新抓包 |
| `-2013` | 登录失效 | 重新抓包 |
| `-2041` | 鉴权失败 | 重新抓包 |

**没触发**——先看 cron-job.org 的执行历史有没有 `204`。有 204 说明触发成功，问题在 Actions 里；没有就看是不是 PAT 过期或任务被停用。

**重复读了**——状态文件被删或写失败会导致去重静默失效。想清状态不要删文件，用 `SKIP_IF_DONE=0` 跑一次覆盖更安全。

**两个已知的非人类特征**（介意可以改）：Actions 用的是机房 IP 且每次不同；`config.py` 里 `book` / `chapter` 分别随机取值，可能出现「A 书 id 配 B 书章节 id」，建议换成成对的数据。

---

## 目录结构

```
main.py              阅读主流程（续期 → 上报 → 记状态 → 推送）
weread.py            微信读书客户端：签名、上报、续期、cookie 合并
cookie_store.py      登录态持久化（file / gist / branch / none）
state_store.py       「今天是否已读」的跨进程存储，复用同一套后端
keepalive.py         只做续期的保活任务（仅容器模式）
scheduler.py         容器内调度器
push.py              四种推送渠道
config.py            配置、curl 解析、READ_NUM 解析
log_utils.py         日志与进度输出（区分 tty / CI）
scripts/selftest.py  离线自检
deploy.yml           阅读 workflow（含一条兜底 cron）
```
