# wxread2

微信读书自动阅读 / 挑战赛保活脚本（v2）。

在 [findmover/wxread](https://github.com/findmover/wxread) 的基础上重做了**登录态管理**，目标是解决「跑一两周就得重新抓包」的问题。

> 仅供个人学习研究，请遵守微信读书用户协议，风险自负。

---

## v2 改了什么

v1 的做法是：把抓包得到的 cookie 当成一份静态配置，每次运行调 `web/login/renewal` 换一个 `wr_skey`，用完就丢。而微信读书的凭证其实是分层的：

| Cookie | 作用 | 生命周期 |
| --- | --- | --- |
| `wr_vid` | 用户 ID | 长期 |
| `wr_rt` | refresh token，续期接口真正认的凭证 | 长期，**滑动续期**，服务端会轮换 |
| `wr_skey` | access token | 约 1.5～2 小时 |
| `wr_fp` | 设备指纹 | 决定多端会话是否互踢 |

`wr_skey` 两小时就失效，全靠 `wr_rt` 换新的。v1 把续期响应里轮换出来的新 `wr_rt` 一起丢掉了，`wr_rt` 始终停留在抓包那天，绝对有效期一到就表现为「登录掉了」。

v2 的改动：

1. **续期结果落盘**：用 `requests.Session` 承载 cookie，响应里的 `Set-Cookie` 自动合并，一有变化立刻持久化（`cookie_store.py`）。存储后端支持本地文件、仓库分支、Gist 三种。
2. **独立保活任务**：`keepalive.py` 只做续期不阅读，每 6 小时跑一次，把 `wr_rt` 的滑动窗口续上；每天只续一次的话，错过就没有第二次机会。
3. **只在成功时写盘**：续期响应未明确 `succ=1` 时不覆盖现有凭证，避免把一套坏 cookie 存进去。
4. **有界重试**：鉴权失败最多重试 3 轮，不再有死循环；`rt` 封顶 60 秒，异常间隔不会被当成长时间刷。
5. **请求节奏加抖动**：固定 30 秒整的间隔本身就是机器人特征。
6. 修了 v1 的 Dockerfile：缺 `APScheduler` 却 `CMD scheduler.py`，容器根本起不来。

## 快速开始

### 一、抓包

1. 浏览器打开 [weread.qq.com](https://weread.qq.com/) 并登录，随便打开一本书翻几页。
2. F12 → Network，找到 `https://weread.qq.com/web/book/read` 请求。
3. 右键 → Copy → **Copy as cURL (bash)**。
4. **粘贴前确认 cookie 里有 `wr_rt` 和 `wr_fp`**。缺 `wr_rt` 就无法长期续期；缺 `wr_fp` 则任何一端重新登录都会把脚本这套会话顶掉。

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

| Name | 必填 | 说明 |
| --- | --- | --- |
| `WXREAD_CURL_BASH` | ✅ | 抓包得到的完整 curl 命令 |
| `GH_GIST_ID` | 公开仓库必填 | 私有 Gist 的 id，存放登录态 |
| `GH_GIST_TOKEN` | 公开仓库必填 | 带 `gist` 权限的 PAT |
| `PUSH_METHOD` | | `pushplus` / `serverchan` / `telegram` / `wxpusher` |
| `PUSHPLUS_TOKEN` | | `PUSH_METHOD=pushplus` 时必填 |
| `WXPUSHER_SPT` | | `PUSH_METHOD=wxpusher` 时必填 |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | | `PUSH_METHOD=telegram` 时必填 |
| `SERVERCHAN_SPT` | | `PUSH_METHOD=serverchan` 时必填；Server酱³（`sctp***`，推 App）和 Turbo（`SCT***`，推微信）都支持，自动识别 |

5. 在 **Variables** 里加 `READ_NUM`（阅读次数，每次 30 秒）。支持单值和区间：
   - `120` = 固定 60 分钟
   - `120-160` = **每次运行在 120~160 之间随机**，即每天 60~80 分钟（推荐，避免每天时长完全一致）

第 2、3、4 步可以脚本完成：

```bash
pip install requests pynacl
python scripts/setup_actions_secrets.py
```

它会自动识别仓库、复用系统凭据管理器里的 token、创建 Gist，并把两条 secret 加密写入。只有 PAT 本身得你手动生成（GitHub 没有创建 PAT 的 API）。

**定时任务为什么配两条 cron**

`deploy.yml` 有两条槽位：北京时间 `01:07`（主）和 `11:07`（兜底）。

GitHub 的 `schedule` 只是「尽力而为」，不是保证执行——会延迟（实测 40 分钟到 8 小时不等），偶尔还会整次丢弃。一天只有一次机会的话，丢一次当天就没有阅读了。

两条槽位靠脚本内的**去重**避免读两遍：每次成功后往状态文件里记一笔「今天已完成」（Gist 里是 `wxread_state.json`），第二条 cron 启动时看到当天已记录就直接退出，不推送、不重复阅读。

需要强制重跑时设 `SKIP_IF_DONE=0`。

`deploy.yml` 每天两个槽位跑阅读（去重后实际只读一次），`keepalive.yml` 每 6 小时续期一次。

**但两条槽位仍然不够：GitHub 会丢**

`schedule` 的事件是尽力而为：高峰期延迟（实测 50 分钟 ~ 11 小时），负载够高时**直接丢弃排队中的任务且不重试**。文档原话是 "High load times include the start of every hour" / "some queued jobs may be dropped"。实测下来 `keepalive` 的 12 个窗口只到了 3 个，`wxread` 也会整天空缺。

要真正兜住，需要仓库外面的闹钟主动来敲门：`scripts/watchdog_worker.js` 是一个 Cloudflare Worker，每 15 分钟检查「今天（北京）读过没有」「最近 8 小时续过没有」，缺哪个就 `workflow_dispatch` 补哪个。它只负责触发，防重复仍由脚本内的 state 去重负责。

部署：

1. 生成 fine-grained PAT（不是 classic）：https://github.com/settings/personal-access-tokens/new
   - Repository access → Only select repositories → 本仓库
   - Permissions → **Actions: Read and write**（其他全部 No access）
   - Expiration → 1 年（到期后看门狗会静默失效，记得换）
2. Cloudflare Dashboard → Workers & Pages → Create → Worker，命名 `wxread2-watchdog`
3. 把 `scripts/watchdog_worker.js` 整段粘进编辑器 → Deploy
4. Settings → Variables and Secrets → Add → 类型 **Secret**，名字 `GH_TOKEN`，值填 PAT
5. Settings → Triggers → Cron Triggers → 加 `*/15 * * * *`
6. 浏览器打开 worker 的 `workers.dev` 地址，看到 `wxread: 今天已读，跳过` / `keepalive: 8 小时内续过，跳过` 即为连通

想停掉：删掉 Cron Trigger 即可，仓库侧无需改动。

#### 方式二：Docker / 服务器（推荐，最稳）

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
      READ_NUM: 120-160        # 每天随机 60~80 分钟
      WXREAD_CURL_BASH: |
        curl 'https://weread.qq.com/web/book/read' \
        -H 'accept: application/json, text/plain, */*' \
        .....
      CRON_SCHEDULE: "0 1 * * *"
      KEEPALIVE_HOURS: 6
      PUSH_METHOD: ""
```

```bash
docker compose up -d --build
docker compose logs -f
```

容器内由 `scheduler.py` 调度：`CRON_SCHEDULE` 跑阅读，`KEEPALIVE_HOURS` 跑续期。

#### 方式三：本地手动

```bash
pip install -r requirements.txt
export WXREAD_CURL_BASH="..."   # 或直接改 config.py 里的 cookies
python keepalive.py             # 先验证续期是否正常
python main.py                  # 再跑阅读
```

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WXREAD_CURL_BASH` | 无 | 抓包的 curl，**仅首次作为种子**，之后以持久化的 cookie 为准 |
| `READ_NUM` | `40` | 阅读次数，每次 30 秒。`120` ≈ 60 分钟；`120-160` = 每次随机 60~80 分钟 |
| `SKIP_IF_DONE` | `1` | 当天已完成则跳过，配合两条 cron 防重复阅读；设 `0` 强制重跑 |
| `STATE_FILE` | `./data/state.json` | `file` 后端的状态文件；`gist` / `branch` 自动用同位置的独立文件 |
| `CRON_SCHEDULE` | `0 1 * * *` | 阅读任务 cron |
| `KEEPALIVE_HOURS` | `6` | 续期间隔，别超过 12 |
| `COOKIE_STORE` | 自动 | `gist` / `branch` / `file` / `none`；不填时按 `GH_GIST_ID` → Actions 里的 `branch` → `file` 依次判断 |
| `COOKIE_FILE` | `./data/cookies.json` | `file` 后端的落盘路径 |
| `STATE_BRANCH` | `state` | `branch` 后端用的分支名 |
| `GH_STATE_TOKEN` | 无 | 覆盖 `branch` 后端用的 token，默认用 workflow 自带的 `GITHUB_TOKEN` |
| `GH_GIST_ID` / `GH_GIST_TOKEN` | 无 | `gist` 后端的参数，公开仓库必填 |
| `LOG_LEVEL` | `INFO` | 调成 `DEBUG` 可看完整请求体 |
| `PUSH_METHOD` | 空 | 不填则不推送 |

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
main.py         阅读主流程（编排）
weread.py       微信读书客户端：签名、上报、续期
cookie_store.py 登录态持久化（file / gist）
keepalive.py    只做续期的保活任务
scheduler.py    容器内的调度器
push.py         推送渠道
config.py       配置与 curl 解析
```

## 字段说明

| 字段 | 说明 |
| --- | --- |
| `appId` | 应用标识 |
| `b` | 书籍 id |
| `c` | 内容 id |
| `ci` / `co` / `pr` | 章节索引 / 内容位置 / 页码 |
| `sm` | 当前阅读内容摘要 |
| `rt` | 本次上报的阅读秒数 |
| `ts` | 毫秒时间戳 |
| `rn` | 随机数 |
| `sg` | `sha256(ts + rn + 盐)` |
| `ct` | 秒级时间戳 |
| `ps` / `pc` | 会话 / 客户端标识 |
| `s` | 请求体校验和 |
