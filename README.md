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

1. **续期结果落盘**：用 `requests.Session` 承载 cookie，响应里的 `Set-Cookie` 自动合并，一有变化立刻持久化（`cookie_store.py`）。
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

1. Fork 或直接把本仓库当模板。首次需要在 **Actions** 页面启用 workflow（公开仓库 fork 后定时任务默认不启用）。
2. 建一个**私有 Gist**（内容随便，比如 `{}`），记下 URL 里那串 id。
3. 生成一个带 `gist` 权限的 PAT。
4. **Settings → Secrets and variables → Actions**，添加：

| Name | 必填 | 说明 |
| --- | --- | --- |
| `WXREAD_CURL_BASH` | ✅ | 抓包得到的完整 curl 命令 |
| `GH_GIST_ID` | ✅ | 私有 Gist 的 id，用于存放登录态 |
| `GH_GIST_TOKEN` | ✅ | 带 `gist` 权限的 PAT |
| `PUSH_METHOD` | | `pushplus` / `wxpusher` / `telegram` / `serverchan` |
| `PUSHPLUS_TOKEN` | | `PUSH_METHOD=pushplus` 时必填 |
| `WXPUSHER_SPT` | | `PUSH_METHOD=wxpusher` 时必填 |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | | `PUSH_METHOD=telegram` 时必填 |
| `SERVERCHAN_SPT` | | `PUSH_METHOD=serverchan` 时必填 |

5. 在 **Variables** 里加 `READ_NUM`（阅读次数，每次 30 秒，默认 40 即 20 分钟）。

Actions runner 每次都是干净环境，磁盘留不住东西，所以登录态必须存到 Gist。`deploy.yml` 每天跑阅读，`keepalive.yml` 每 6 小时续期一次。

**Gist 与两条 secret 可以脚本自动配置**，不用手点：

```bash
pip install requests pynacl
python scripts/setup_actions_secrets.py
```

脚本会自动识别仓库、复用系统凭据管理器里的 token、创建 secret gist，并把 `GH_GIST_ID` / `GH_GIST_TOKEN` 加密写入。

唯一的例外是 token 本身：GitHub 没有创建 PAT 的接口，需要你手动生成一次（只勾 `gist`）：

<https://github.com/settings/tokens/new?scopes=gist&description=wxread2-gist>

另外 `WXREAD_CURL_BASH` 必须是你的真实抓包结果，脚本不会代填。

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
      READ_NUM: 40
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
| `READ_NUM` | `40` | 阅读次数，每次 30 秒 |
| `CRON_SCHEDULE` | `0 1 * * *` | 阅读任务 cron |
| `KEEPALIVE_HOURS` | `6` | 续期间隔，别超过 12 |
| `COOKIE_STORE` | 自动 | `file` / `gist` / `none`；不填时配了 `GH_GIST_ID` 就走 gist |
| `COOKIE_FILE` | `./data/cookies.json` | `file` 后端的落盘路径 |
| `GH_GIST_ID` / `GH_GIST_TOKEN` | 无 | `gist` 后端的参数 |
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
