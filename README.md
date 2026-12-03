# wxread2

微信读书自动阅读 / 挑战赛保活脚本（v2）。

在 [findmover/wxread](https://github.com/findmover/wxread) 的基础上重做了**登录态管理**，目标是解决「跑一两周就得重新抓包」的问题。

> 仅供个人学习研究，请遵守微信读书用户协议，风险自负。

---

## 为什么 v1 会「半个月掉一次登录」

v1 把抓包得到的 cookie 当成一份静态配置：每次运行调 `web/login/renewal` 换一个 `wr_skey`，用完就丢。但微信读书的凭证是分层的：

| Cookie | 作用 | 生命周期 |
| --- | --- | --- |
| `wr_vid` | 用户 ID | 长期 |
| `wr_rt` | refresh token，续期接口真正认的凭证 | 长期，**滑动续期**，服务端会轮换 |
| `wr_skey` | access token | 约 1.5～2 小时 |
| `wr_fp` | 设备指纹 | 决定多端会话是否互踢 |

`wr_skey` 两小时就失效，全靠 `wr_rt` 换新的。v1 把续期响应里**轮换出来的新 `wr_rt` 一起丢掉**，`wr_rt` 始终停留在抓包那天，绝对有效期一到就表现为「登录掉了」。

三个加速因素：缺 `wr_fp` 时任何一端重新登录都会顶掉脚本这套会话；每天只续期一次，错过窗口没有第二次机会；进程一退内存里的新凭证全丢。

## v2 改了什么

1. **续期结果落盘**：用 `requests.Session` 承载 cookie，响应里的 `Set-Cookie` 自动合并，一有变化立刻持久化（`cookie_store.py`）。存储后端支持本地文件、仓库分支、Gist 三种。
2. **独立保活任务**：`keepalive.py` 只续期不阅读，每 6 小时一次，把 `wr_rt` 的滑动窗口续上。
3. **只在成功时写盘**：续期响应未明确 `succ=1` 时不覆盖现有凭证，避免把一套坏 cookie 存进去。
4. **有界重试**：鉴权失败最多续期 3 轮；网络抖动单独退避重试 3 次；`rt` 封顶 60 秒。
5. **请求节奏加抖动**：固定 30 秒整的间隔本身就是机器人特征。
6. **多 cron 槽位 + 脚本内去重**：GitHub 会丢定时任务，多给几次机会，同时保证一天只读一次（见下文）。
7. 修了 v1 的 Dockerfile：缺 `APScheduler` 却 `CMD scheduler.py`，容器根本起不来。

## 快速开始

### 一、抓包

1. 浏览器打开 [weread.qq.com](https://weread.qq.com/) 并登录，随便打开一本书翻几页。
2. F12 → Network，找到 `https://weread.qq.com/web/book/read` 请求。
3. 右键 → Copy → **Copy as cURL (bash)**。
4. **粘贴前确认 cookie 里有 `wr_rt` 和 `wr_fp`**。缺 `wr_rt` 无法长期续期；缺 `wr_fp` 则任何一端重新登录都会把脚本这套会话顶掉。

### 二、部署

#### 方式一：GitHub Actions

runner 每次都是干净环境，磁盘留不住东西，所以登录态必须存到外部。选哪种取决于仓库可见性：

| 仓库 | 存储方式 | 需要的额外东西 |
| --- | --- | --- |
| **公开** | 私有 Gist | 一个带 `gist` 权限的 PAT |
| **私有** | 仓库的 `state` 分支 | 无，用 workflow 自带的 `GITHUB_TOKEN` |

公开仓库不要用 `state` 分支——那等于把 cookie 贴在首页。`RepoBranchCookieStore` 也会主动拒绝在公开仓库写入。

下面按**公开仓库 + Gist** 说明（私有仓库把 `GH_GIST_ID` / `GH_GIST_TOKEN` 留空即可自动走分支）。

1. 首次需要在 **Actions** 页面启用 workflow（fork 来的仓库定时任务默认不启用）。
2. 建一个 **secret Gist**：<https://gist.github.com/> → 文件名 `wxread_cookies.json`，内容 `{"cookies": {}}` → **Create secret gist** → URL 末尾那串 32 位十六进制就是 `GH_GIST_ID`。
3. 生成一个**只勾 `gist`** 的 PAT：<https://github.com/settings/tokens/new?scopes=gist&description=wxread2-gist>
4. **Settings → Secrets and variables → Actions**，添加：

   | 名字 | 值 |
   | --- | --- |
   | `WXREAD_CURL_BASH` | 第一步抓到的 curl 全文 |
   | `GH_GIST_ID` | 第 2 步的 32 位 id |
   | `GH_GIST_TOKEN` | 第 3 步的 PAT |

5. 想推送就在 Secrets 里加 `PUSH_METHOD` 和对应的 token（见「环境变量」）。
6. 在 **Settings → Variables** 里加 `READ_NUM`，例如 `120-160`（每天随机 60~80 分钟）。

也可以手动跑一次验证：Actions → `wxread` → Run workflow。

#### 方式二：Docker / 服务器（最稳）

```yaml
services:
  wxread2:
    build: .
    container_name: wxread2
    restart: unless-stopped
    volumes:
      - ./data:/app/data        # 登录态存在这里，务必持久化
    environment:
      TZ: "Asia/Shanghai"
      READ_NUM: 120-160         # 每天随机 60~80 分钟
      WXREAD_CURL_BASH: |
        curl 'https://weread.qq.com/web/book/read' \
        -H 'accept: application/json, text/plain, */*' \
        .....
      CRON_SCHEDULE: "37 1 * * *"
      KEEPALIVE_HOURS: 6
      PUSH_METHOD: ""
```

```bash
docker compose up -d --build
docker compose logs -f
```

容器内由 `scheduler.py` 调度：`CRON_SCHEDULE` 跑阅读，`KEEPALIVE_HOURS` 跑续期。**有常开的机器就优先用这个方式**——自己的 cron 不会像 GitHub 那样丢任务，也不会有机房 IP 频繁变化的风控问题。

#### 方式三：本地手动

```bash
pip install -r requirements.txt
export WXREAD_CURL_BASH="..."   # 或直接改 config.py 里的 cookies
python keepalive.py             # 先验证续期是否正常
python main.py                  # 再跑阅读
```

## 定时任务为什么配了 6 个槽位

`deploy.yml` 里是一条表达式、六个时间点（北京时间 `01:37 / 05:37 / 09:37 / 13:37 / 17:37 / 21:37`）。

原因是 GitHub 的 `schedule` 只是「尽力而为」，官方文档原话：

> The `schedule` event can be delayed during periods of high loads of GitHub Actions workflow runs.
> High load times include the start of every hour.
> If the load is sufficiently high enough, some queued jobs may be dropped.

实测数据（2026-12 前后连续几天）：

| 工作流 | 应到窗口 | 实到 | 延迟范围 |
| --- | --- | --- | --- |
| `wxread`（当时 2 槽位） | 6 | 3 | 4 小时 34 分 ~ 11 小时 18 分 |
| `keepalive`（当时 4 槽位/天） | 12 | 3 | 50 ~ 116 分钟 |

也就是说：**只配一两个槽位，必然有整天空缺的日子**。多槽位相当于多几次抽奖机会，成本只是几次几十秒的空转。

两个细节：

- **分钟数取 `:37` / `:43`，避开整点**。文档明确建议 "schedule your workflow to run at a different time of the hour"，`:07`、`:13` 这种紧贴整点的位置最容易进延迟队列甚至被丢。
- **多槽位不会读多遍**。每次成功都会在状态文件里写 `date / status=ok`，后面到场的槽位读到就退出（20 秒内），不推送也不重复上报。

想强制重跑某天：设 `SKIP_IF_DONE=0`。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WXREAD_CURL_BASH` | 无 | 抓包的 curl，**仅首次作为种子**，之后以持久化的 cookie 为准 |
| `READ_NUM` | `40` | 阅读次数，每次 30 秒。`120` ≈ 60 分钟；`120-160` = 每次随机 60~80 分钟 |
| `SKIP_IF_DONE` | `1` | 当天已完成则跳过；设 `0` 强制重跑 |
| `STATE_FILE` | `./data/state.json` | `file` 后端的状态文件；`gist` / `branch` 自动用同位置的独立文件 |
| `CRON_SCHEDULE` | `0 1 * * *` | 阅读任务 cron（仅容器方式） |
| `KEEPALIVE_HOURS` | `6` | 续期间隔，别超过 12 |
| `COOKIE_STORE` | 自动 | `gist` / `branch` / `file` / `none`；不填时按 `GH_GIST_ID` → Actions 里的 `branch` → `file` 依次判断 |
| `COOKIE_FILE` | `./data/cookies.json` | `file` 后端的落盘路径 |
| `STATE_BRANCH` | `state` | `branch` 后端用的分支名 |
| `GH_STATE_TOKEN` | 无 | 覆盖 `branch` 后端用的 token，默认用 workflow 自带的 `GITHUB_TOKEN` |
| `GH_GIST_ID` / `GH_GIST_TOKEN` | 无 | `gist` 后端的参数，公开仓库必填 |
| `LOG_LEVEL` | `INFO` | 调成 `DEBUG` 可看完整请求体 |
| `PUSH_METHOD` | 空 | `pushplus` / `serverchan` / `wxpusher` / `telegram`，不填则不推送 |

## 状态文件长什么样

去重和诊断都靠它（Gist 后端是 `wxread_state.json`，文件后端是 `./data/state.json`）：

```json
{"cookies": {
  "date": "2026-12-03",
  "status": "ok",
  "minutes": "69.0",
  "read_num": "138",
  "started_at": "2026-12-03 10:01",
  "finished_at": "2026-12-03 11:15"
}}
```

`date` 取的是**开始时刻**的北京时间，深夜跑完跨过零点也不会占掉第二天的名额。`status` 只有 `ok` 才算已完成——失败的那次不留记录，后面的槽位才有机会补跑。

## 自检

改完代码不用连真实账号，先跑离线自检（纯函数 + 去重逻辑）：

```bash
python scripts/selftest.py
```

覆盖 `READ_NUM` 各种写法、curl 解析（单/双引号、`-H Cookie` 与 `-b`）、签名、上报体生成、状态去重。

## 掉登录怎么排查

看日志里的这两行：

- `登录态已更新：wr_skey` 或 `wr_skey, wr_rt` → 续期正常，轮换接住了。
- `续期未生效：HTTP 200，succ=0，errCode=xxx` → `wr_rt` 被服务端拒绝，需要重新抓包。

常见错误码：

| errCode | 含义 | 处理 |
| --- | --- | --- |
| `-2010` | 用户不存在 / 缺 `wr_skey` | 重新抓包 |
| `-2012` | 登录超时（多为被另一端顶掉） | 检查 `wr_fp` 是否稳定，重新抓包 |
| `-2013` | 登录失效 | 重新抓包 |
| `-2041` | 鉴权失败 | 重新抓包 |

另外两点值得注意：

- **IP 频繁变化**会被风控额外关注。GitHub Actions 用的是机房 IP 且每次都换，有 VPS 的话挪过去更稳。
- `config.py` 里的 `book` / `chapter` 是随机交叉配对的，等于拿 A 书的 id 配 B 书的章节 id。这是明显的非人类特征，建议改成成对的数据。

## 目录结构

```
main.py          阅读主流程（续期 → 上报 → 记状态 → 推送）
weread.py        微信读书客户端：签名、上报、续期
cookie_store.py  登录态持久化（file / gist / branch）
state_store.py   「今天是否已读」的跨进程存储，复用上面的后端
keepalive.py     只做续期的保活任务
scheduler.py     容器内的调度器
push.py          推送渠道
config.py        配置与 curl 解析
log_utils.py     日志与进度输出（区分 tty / CI）
scripts/selftest.py  离线自检
```

## 上报字段

`b` / `c` / `rt` / `ts` / `rn` / `sg` / `ct` 每次上报都由 `main.build_payload` 重算，`config.data` 里的旧值只是骨架，不用手改。

| 字段 | 说明 |
| --- | --- |
| `appId` | 应用标识 |
| `b` | 书籍 id |
| `c` | 内容 id |
| `ct` | 上报时间戳（秒） |
| `rt` | 本次阅读时长（秒），封顶 60 |
| `ts` / `rn` / `sg` | 毫秒时间戳 / 随机数 / 签名 |
| `ci` / `co` / `pr` | 章节索引 / 内容位置 / 页码 |
| `sm` | 当前阅读内容摘要 |
