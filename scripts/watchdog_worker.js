/**
 * wxread2 外部看门狗 —— Cloudflare Worker 版
 * ==========================================
 * 为什么需要它
 * ------------
 * GitHub 的 schedule 是「尽力而为」：高峰期会延迟（实测延迟 50 分钟 ~ 11 小时），
 * 负载够高时直接丢弃排队的任务，而且丢弃后不重试。仓库自己的两条 cron 槽位
 * 实测命中率只有 25%~50%，靠它兜底等于没兜。
 *
 * 这个 Worker 由 Cloudflare 的 Cron Trigger 每 15 分钟唤醒一次，做两件事：
 *   1. 今天（北京时间）还没读过书 → 调 workflow_dispatch 触发一次阅读
 *   2. 最近 8 小时没有成功的续期 → 触发一次 keepalive
 *
 * 为什么这样做不会重复读
 * ----------------------
 * 这里只负责「确保今天有人触发」；真正防止读两遍的是 main.py 里的 state 去重
 * （Gist 里的 wxread_state.json）。即使这里误触发，脚本读到状态也会秒退。
 *
 * 部署前准备
 * ----------
 * 生成一个 fine-grained PAT（不是 classic）：
 *   https://github.com/settings/personal-access-tokens/new
 *   - Repository access: Only select repositories → huanli1997/wxread2
 *   - Permissions → Actions: Read and write   （其它全部留 No access）
 *   - Expiration: 1 年
 * 只需要这一个权限：读运行列表 + 触发工作流。不需要 Contents，也不需要 Gist。
 *
 * 部署步骤（网页点点就行，不用装 wrangler）
 * ------------------------------------------
 *   1. Cloudflare Dashboard → Workers & Pages → Create → Worker，命名 wxread2-watchdog
 *   2. Edit code，把本文件内容整段粘进去，Deploy
 *   3. Settings → Variables and Secrets → Add → 类型选 Secret，
 *      名字 GH_TOKEN，值就是上面那个 PAT
 *   4. Settings → Triggers → Cron Triggers → Add Cron Trigger，填 */15 * * * *
 *   5. 浏览器打开 https://wxread2-watchdog.<你的子域>.workers.dev 看返回文字，
 *      出现「今天已读，跳过」或「已触发」就说明通了
 *
 * 想用 wrangler 的话，wrangler.toml 只要这几行：
 *   name = "wxread2-watchdog"
 *   main = "scripts/watchdog_worker.js"
 *   compatibility_date = "2026-01-01"
 *   [triggers]
 *   crons = ["*/15 * * * *"]
 */

const REPO = 'huanli1997/wxread2';
const READ_WORKFLOW = 'deploy.yml';
const KEEPALIVE_WORKFLOW = 'keepalive.yml';
const REF = 'main';

const MAX_READ_ATTEMPTS_PER_DAY = 3;   // 今天触发失败这么多次就停手，别每 15 分钟骚扰一次
const KEEPALIVE_STALE_HOURS = 8;       // 距上次成功续期超过这么久就补一次
const KEEPALIVE_RETRY_HOURS = 2;       // 失败后至少隔这么久再试，避免刷屏

export default {
  // Cron Trigger 入口
  async scheduled(event, env, ctx) {
    ctx.waitUntil(report(env));
  },

  // HTTP 入口，用来手动测试
  async fetch(request, env) {
    return new Response((await report(env)) + '\n', {
      headers: { 'content-type': 'text/plain; charset=utf-8' },
    });
  },
};

async function report(env) {
  const lines = [];
  for (const [name, fn] of [
    ['wxread', ensureRead],
    ['keepalive', ensureKeepalive],
  ]) {
    try {
      lines.push(`${name}: ${await fn(env)}`);
    } catch (err) {
      lines.push(`${name}: 异常 ${err.message}`);
    }
  }
  return lines.join('\n');
}

// ---------- 阅读 ----------

async function ensureRead(env) {
  const since = beijingDayStartUtc();
  const runs = await listRuns(READ_WORKFLOW, since, env);

  if (runs.some((r) => ['queued', 'in_progress', 'waiting', 'pending'].includes(r.status))) {
    return '正在跑，跳过';
  }
  if (runs.some((r) => r.conclusion === 'success')) {
    return '今天已读，跳过';
  }
  if (runs.length >= MAX_READ_ATTEMPTS_PER_DAY) {
    return `今天已触发 ${runs.length} 次都没成功，停手等人工处理`;
  }
  return await dispatch(READ_WORKFLOW, env);
}

// ---------- 续期 ----------

async function ensureKeepalive(env) {
  const recent = await listRuns(
    KEEPALIVE_WORKFLOW,
    new Date(Date.now() - KEEPALIVE_STALE_HOURS * 3600 * 1000),
    env,
  );

  if (recent.some((r) => ['queued', 'in_progress', 'waiting', 'pending'].includes(r.status))) {
    return '续期正在跑，跳过';
  }
  if (recent.some((r) => r.conclusion === 'success')) {
    return `${KEEPALIVE_STALE_HOURS} 小时内续过，跳过`;
  }
  // 失败后冷却，别 15 分钟一次地重试
  const cooldown = await listRuns(
    KEEPALIVE_WORKFLOW,
    new Date(Date.now() - KEEPALIVE_RETRY_HOURS * 3600 * 1000),
    env,
  );
  if (cooldown.length > 0) {
    return `上次尝试在 ${KEEPALIVE_RETRY_HOURS} 小时内，冷却中`;
  }
  return await dispatch(KEEPALIVE_WORKFLOW, env);
}

// ---------- GitHub API ----------

async function listRuns(workflow, since, env) {
  const url =
    `https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/runs` +
    `?created=${encodeURIComponent('>=' + since.toISOString())}&per_page=50`;
  const res = await fetch(url, { headers: headers(env) });
  if (!res.ok) throw new Error(`查运行列表失败 HTTP ${res.status}`);
  return (await res.json()).workflow_runs || [];
}

async function dispatch(workflow, env) {
  const res = await fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/dispatches`,
    {
      method: 'POST',
      headers: { ...headers(env), 'content-type': 'application/json' },
      body: JSON.stringify({ ref: REF }),
    },
  );
  if (res.status === 204) return '已触发';
  if (res.status === 404) return '触发失败：token 没有 Actions 写权限，或工作流文件名不对';
  return `触发失败 HTTP ${res.status} ${(await res.text()).slice(0, 120)}`;
}

function headers(env) {
  return {
    authorization: `Bearer ${env.GH_TOKEN}`,
    accept: 'application/vnd.github+json',
    'user-agent': 'wxread2-watchdog',
    'x-github-api-version': '2022-11-28',
  };
}

/** 北京时间今天 00:00 对应的 UTC 时刻。 */
function beijingDayStartUtc() {
  const bj = new Date(Date.now() + 8 * 3600 * 1000);
  const utcMidnight = Date.UTC(bj.getUTCFullYear(), bj.getUTCMonth(), bj.getUTCDate());
  return new Date(utcMidnight - 8 * 3600 * 1000);
}
