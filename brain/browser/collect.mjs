#!/usr/bin/env node
// 零依赖浏览器采集器：Node 22 内置 WebSocket 驱动 Chrome DevTools Protocol。
// 入参：--config runtime.json（Python 侧生成），输出：JSONL 文件 + stdout 汇总 JSON。
import { spawn } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync } from 'node:fs';
import { dirname } from 'node:path';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith('--')) continue;
    const k = a.slice(2);
    const v = argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : 'true';
    args[k] = v;
  }
  return args;
}

class CDP {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.id = 0;
    this.pending = new Map();
  }
  async open() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((res, rej) => {
      const t = setTimeout(() => rej(new Error('CDP WebSocket 连接超时')), 15000);
      this.ws.onopen = () => { clearTimeout(t); res(); };
      this.ws.onerror = () => { clearTimeout(t); rej(new Error('CDP WebSocket 连接失败')); };
    });
    this.ws.onmessage = (ev) => {
      let m;
      try { m = JSON.parse(ev.data); } catch { return; }
      if (m.id && this.pending.has(m.id)) {
        const { res, rej, timer } = this.pending.get(m.id);
        clearTimeout(timer);
        this.pending.delete(m.id);
        if (m.error) rej(new Error(m.error.message || JSON.stringify(m.error)));
        else res(m.result);
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((res, rej) => {
      const timer = setTimeout(() => { this.pending.delete(id); rej(new Error(`CDP 超时: ${method}`)); }, 30000);
      this.pending.set(id, { res, rej, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression) {
    const r = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) {
      throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text || '页面脚本异常');
    }
    return r.result?.value;
  }
  close() { try { this.ws.close(); } catch {} }
}

async function httpJson(url, method = 'GET') {
  const r = await fetch(url, { method });
  const text = await r.text();
  try { return JSON.parse(text); } catch { return text; }
}

async function ensureBrowser(cfg) {
  const base = `http://127.0.0.1:${cfg.port}`;
  try {
    const v = await httpJson(`${base}/json/version`);
    if (v && v.webSocketDebuggerUrl) return { launched: false, base };
  } catch {}
  if (!existsSync(cfg.chrome)) throw new Error(`找不到浏览器可执行文件：${cfg.chrome}`);
  mkdirSync(cfg.profile_dir, { recursive: true });
  const args = [
    `--remote-debugging-port=${cfg.port}`,
    `--user-data-dir=${cfg.profile_dir}`,
    '--no-first-run', '--no-default-browser-check', '--disable-session-crashed-bubble',
    '--hide-crash-restore-bubble', '--remote-allow-origins=*', '--window-size=1360,900',
    '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
    '--lang=zh-CN',
  ];
  if (cfg.profile_directory) args.push(`--profile-directory=${cfg.profile_directory}`);
  if (cfg.headless) args.push('--headless=new');
  args.push('about:blank');
  const child = spawn(cfg.chrome, args, { detached: true, stdio: 'ignore' });
  child.unref();
  for (let i = 0; i < 60; i++) {
    await sleep(500);
    try {
      const v = await httpJson(`${base}/json/version`);
      if (v && v.webSocketDebuggerUrl) return { launched: true, base, browserWs: v.webSocketDebuggerUrl };
    } catch {}
  }
  throw new Error('浏览器启动超时：若使用真实配置请先完全退出 Chrome；或改用 copied 模式');
}

async function closeBrowser(browserWs) {
  if (!browserWs) return;
  try {
    const c = new CDP(browserWs);
    await c.open();
    await c.send('Browser.close').catch(() => {});
    c.close();
  } catch {}
}

// ---- 页面内脚本（作为普通函数序列化后注入，避免转义问题）----
function collectLinksInPage(pattern, expandTexts, rounds) {
  return (async () => {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    let re;
    try { re = new RegExp(pattern); } catch { return []; }
    const all = new Map();
    const merge = () => {
      for (const a of document.querySelectorAll('a[href]')) {
        const href = a.getAttribute('href') || '';
        const hit = re.exec(href);
        if (!hit) continue;
        const id = hit[1] || hit[0];
        if (all.has(id)) continue;
        const title = (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120);
        let url;
        try { url = new URL(a.href, location.href).href; } catch { continue; }
        all.set(id, { id, url, list_title: title });
      }
    };
    const scrollers = () => [...document.querySelectorAll('*')].filter((el) => {
      if (el.scrollHeight <= el.clientHeight + 40) return false;
      const st = getComputedStyle(el);
      if (!['auto', 'scroll', 'overlay'].includes(st.overflowY)) return false;
      return !!el.querySelector('a[href]');
    }).slice(0, 5);
    for (let i = 0; i < rounds; i++) {
      for (const el of document.querySelectorAll('button, [role="button"], span, div, a')) {
        if (el.children.length > 2) continue;
        const t = (el.textContent || '').trim();
        if (t && t.length <= 24 && expandTexts.some((e) => t === e || t.includes(e))) {
          try { el.click(); } catch {}
        }
      }
      merge();
      for (const el of scrollers()) el.scrollTop = el.scrollHeight;
      try { window.scrollTo(0, document.body.scrollHeight); } catch {}
      await sleep(900);
    }
    merge();
    return [...all.values()];
  })();
}

function extractDetailInPage(sel) {
  return (() => {
    const pick = (list) => {
      for (const s of list || []) {
        let els = [];
        try { els = [...document.querySelectorAll(s)]; } catch { continue; }
        if (els.length) return els;
      }
      return [];
    };
    const u = pick(sel.user_selectors);
    const a = pick(sel.assistant_selectors);
    let items = [];
    if (u.length || a.length) {
      const seen = new Set();
      for (const [role, arr] of [['user', u], ['assistant', a]]) {
        for (const el of arr) {
          if (seen.has(el)) continue;
          seen.add(el);
          items.push({ el, role });
        }
      }
      items.sort((x, y) => (x.el.compareDocumentPosition(y.el) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
      items = items.map((it) => ({ role: it.role, text: (it.el.innerText || '').trim() })).filter((x) => x.text);
    }
    if (!items.length) {
      const main = document.querySelector('main') || document.querySelector('[role="main"]') || document.body;
      const text = (main.innerText || '').trim();
      if (text) items = [{ role: 'unknown', text }];
    }
    const tEl = pick(sel.title_selectors)[0];
    const title = (tEl ? tEl.innerText : document.title || '').replace(/\s+/g, ' ').trim().slice(0, 160);
    return { title, messages: items.slice(0, 3000), href: location.href };
  })();
}

async function goto(cdp, url, settleMs) {
  await cdp.send('Page.navigate', { url });
  const deadline = Date.now() + 25000;
  while (Date.now() < deadline) {
    await sleep(400);
    try {
      const state = await cdp.eval('document.readyState');
      const href = await cdp.eval('location.href');
      if (state === 'complete' && !href.startsWith('about:')) break;
    } catch {}
  }
  await sleep(settleMs);
}

async function pageReady(cdp, recipe) {
  const sels = [...(recipe.user_selectors || []), ...(recipe.assistant_selectors || [])];
  if (!sels.length) return true;
  try {
    return await cdp.eval(`(() => { for (const s of ${JSON.stringify(sels)}) { try { if (document.querySelector(s)) return true; } catch {} } return false; })()`);
  } catch { return false; }
}

async function waitReady(cdp, recipe, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await pageReady(cdp, recipe)) return true;
    await sleep(500);
  }
  return await pageReady(cdp, recipe);
}

// 直接打开链接不渲染时的兜底：回首页 → 滚侧栏找到该对话链接 → 点击进入（SPA 内跳转）
async function openViaClick(cdp, recipe, id) {
  await goto(cdp, recipe.url, recipe.settle_ms ?? 4000);
  for (const sel of recipe.prep_selectors || []) {
    try {
      const clicked = await cdp.eval(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el) return false; el.click(); return true; })()`);
      if (clicked) await sleep(1500);
    } catch {}
  }
  for (let i = 0; i < 15; i++) {
    let clicked = false;
    try {
      clicked = await cdp.eval(`(() => {
        const a = [...document.querySelectorAll('a[href]')].find((x) => (x.getAttribute('href') || '').includes(${JSON.stringify(id)}));
        if (a) { a.click(); return true; }
        const sc = [...document.querySelectorAll('*')].filter((e) => e.scrollHeight > e.clientHeight + 30 && ['auto', 'scroll', 'overlay'].includes(getComputedStyle(e).overflowY) && e.querySelector('a[href]'));
        for (const e of sc) e.scrollTop = e.scrollHeight;
        return false;
      })()`);
    } catch {}
    if (clicked) return true;
    await sleep(700);
  }
  return false;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!args.config) { console.error('缺少 --config'); process.exit(2); }
  const cfg = JSON.parse(readFileSync(args.config, 'utf-8'));
  const recipe = cfg.recipe;
  const outPath = cfg.out;
  const seen = new Set(cfg.seen || []);
  const summary = { ok: false, site: cfg.site, found: 0, collected: 0, skipped: 0, truncated: false,
                    login_suspected: false, error: '', final_url: '' };

  let browser;
  try {
    browser = await ensureBrowser(cfg);
  } catch (e) {
    summary.error = String(e.message || e);
    console.log(JSON.stringify(summary));
    process.exit(1);
  }
  const base = browser.base;
  let cdp;
  try {
    const target = await httpJson(`${base}/json/new?about:blank`, 'PUT');
    if (!target || !target.webSocketDebuggerUrl) throw new Error('无法创建页面目标');
    cdp = new CDP(target.webSocketDebuggerUrl);
    await cdp.open();
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await goto(cdp, recipe.url, recipe.settle_ms ?? 4000);
    summary.final_url = await cdp.eval('location.href').catch(() => '');
    if (!summary.final_url) {
      await sleep(1500);
      summary.final_url = await cdp.eval('location.href').catch(() => '');
    }

    if (cfg.login_mode) {
      summary.ok = true;
      summary.login_mode = true;
      console.log(JSON.stringify(summary));
      return; // 不关浏览器，留给用户登录
    }

    if (/login|signin|sign_in|passport|auth\./i.test(summary.final_url)) {
      summary.login_suspected = true;
      throw new Error('页面跳转到了登录页，需要先登录该站点');
    }

    // 有些站点（如 Gemini）历史列表要先把侧栏展开才渲染
    for (const sel of recipe.prep_selectors || []) {
      try {
        const clicked = await cdp.eval(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el) return false; el.click(); return true; })()`);
        if (clicked) await sleep(1800);
      } catch {}
    }

    const links = await cdp.eval(`(${collectLinksInPage.toString()})(${JSON.stringify(recipe.link_regex)}, ${JSON.stringify(recipe.expand_texts || [])}, ${Number(recipe.scroll_rounds ?? 10)})`);
    const list = Array.isArray(links) ? links : [];
    summary.found = list.length;
    if (!list.length) {
      summary.login_suspected = /login|signin|sign_in|auth/i.test(summary.final_url);
    }

    mkdirSync(dirname(outPath), { recursive: true });
    const started = Date.now();
    const timeoutMs = (cfg.timeout_sec ?? 600) * 1000;
    const waitMs = recipe.detail_wait_ms ?? cfg.wait_ms ?? 2500;
    const refresh = new Set(cfg.refresh_ids || []);
    for (const link of list) {
      const isRefresh = refresh.has(link.id);
      if (seen.has(link.id) && !isRefresh) { summary.skipped++; continue; }
      if (summary.collected >= (cfg.limit ?? 20) && !isRefresh) { summary.truncated = true; break; }
      if (Date.now() - started > timeoutMs) { summary.truncated = true; break; }
      try {
        if (recipe.nav_delay_ms) await sleep(recipe.nav_delay_ms);
        await goto(cdp, link.url, waitMs);
        let ready = await waitReady(cdp, recipe, recipe.ready_timeout_ms ?? 6000);
        if (!ready && recipe.click_fallback) {
          if (await openViaClick(cdp, recipe, link.id)) {
            ready = await waitReady(cdp, recipe, recipe.click_fallback_timeout_ms ?? 12000);
          }
        }
        if (ready) await sleep(recipe.post_ready_ms ?? 500);
        const detail = await cdp.eval(`(${extractDetailInPage.toString()})(${JSON.stringify({
          user_selectors: recipe.user_selectors || [],
          assistant_selectors: recipe.assistant_selectors || [],
          title_selectors: recipe.title_selectors || [],
        })})`);
        if (!detail || !detail.messages || !detail.messages.length) continue;
        if (recipe.require_url_regex && !new RegExp(recipe.require_url_regex).test(detail.href || '')) {
          summary.dropped = (summary.dropped || 0) + 1;
          continue;
        }
        const title = (detail.title && detail.title !== 'about:blank') ? detail.title : (link.list_title || link.id);
        const record = {
          site: cfg.site, id: link.id, url: link.url, final_url: detail.href || link.url,
          title, list_title: link.list_title || '', captured_at: new Date().toISOString(),
          messages: detail.messages,
        };
        appendFileSync(outPath, JSON.stringify(record) + '\n', 'utf-8');
        summary.collected++;
      } catch (e) {
        summary.error = summary.error ? `${summary.error}; ${e.message}` : String(e.message || e);
      }
    }
    summary.ok = true;
  } catch (e) {
    summary.error = String(e.message || e);
  } finally {
    if (cdp) cdp.close();
    if (browser.launched && !cfg.login_mode) await closeBrowser(browser.browserWs);
  }
  console.log(JSON.stringify(summary));
  process.exit(summary.ok ? 0 : 1);
}

main();
