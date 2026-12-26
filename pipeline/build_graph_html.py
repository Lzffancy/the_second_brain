"""从本地本体库生成离线可交互的知识图谱 HTML（The Second Brain · 神经星野）。

用法：
    python pipeline/build_graph_html.py

输出：data/graph/entity_graph.html（含真实实体名与引文，位于 gitignored 目录，不进公开仓库）。
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ONTOLOGY_DB = ROOT / "data" / "ontology" / "final_v1" / "ontology.db"
OUT = ROOT / "data" / "graph" / "entity_graph.html"

TOPIC_LIMIT = 400
MAX_ENTITIES_PER_THREAD = 8
RECORDS_PER_NODE = 8
QUOTE_MAX = 180


def load_graph() -> dict:
    con = sqlite3.connect(ONTOLOGY_DB)
    entities = {
        eid: {"id": eid, "name": name, "kind": kind, "status": status, "aliases": aliases}
        for eid, kind, name, status, aliases in con.execute(
            "select id, kind, canonical_name, status, aliases_json from entities"
        )
    }
    threads = {
        tid: {"title": title, "date": date, "source": source_name, "session": session_id,
              "source_type": source_type, "evidence_count": evidence_count, "assertion_count": assertion_count}
        for tid, title, date, source_name, session_id, source_type, evidence_count, assertion_count in con.execute(
            "select thread_id, title, date, source_name, session_id, source_type, evidence_count, assertion_count from threads"
        )
    }
    ai_tids = {tid for tid, t in threads.items() if t["source_type"] == "ai_chat"}
    evidence: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
    for tid, ref, speaker, time, quote in con.execute(
        "select thread_id, source_ref, speaker, time, quote from evidence"
    ):
        if quote:
            evidence[tid].append((ref or "", speaker or "", time or "", quote))
    assertions: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for tid, text, adoption, status in con.execute(
        "select thread_id, text, adoption_level, status from assertions"
    ):
        if text:
            assertions[tid].append((text, adoption or "", status or ""))

    thread_entities: dict[str, set[str]] = defaultdict(set)
    entity_threads: dict[str, set[str]] = defaultdict(set)
    entity_ai_threads: dict[str, set[str]] = defaultdict(set)
    for table in ("thread_topics", "thread_projects", "thread_participants"):
        for tid, eid in con.execute(f"select thread_id, entity_id from {table}"):
            thread_entities[tid].add(eid)
            entity_threads[eid].add(tid)
            if tid in ai_tids:
                entity_ai_threads[eid].add(tid)
    con.close()

    degree: dict[str, int] = {eid: len(tids) for eid, tids in entity_threads.items()}
    selected = {eid for eid, e in entities.items() if e["kind"] in ("person", "project")}
    topics = sorted(
        (eid for eid, e in entities.items() if e["kind"] == "topic" and degree.get(eid, 0) > 0),
        key=lambda eid: (-degree[eid], eid),
    )
    selected.update(topics[:TOPIC_LIMIT])
    ai_topics = sorted(
        (eid for eid in entity_ai_threads if entities.get(eid, {}).get("kind") == "topic"),
        key=lambda eid: (-len(entity_ai_threads[eid]), eid),
    )
    selected.update(ai_topics)

    pair_weights: dict[tuple[str, str], int] = defaultdict(int)
    pair_weights_ai: dict[tuple[str, str], int] = defaultdict(int)
    used_threads = 0
    for tid, eids in thread_entities.items():
        picked = sorted((e for e in eids if e in selected), key=lambda e: -degree.get(e, 0))[:MAX_ENTITIES_PER_THREAD]
        if len(picked) < 2:
            continue
        used_threads += 1
        is_ai = tid in ai_tids
        for i in range(len(picked)):
            for j in range(i + 1, len(picked)):
                key = (picked[i], picked[j]) if picked[i] < picked[j] else (picked[j], picked[i])
                pair_weights[key] += 1
                if is_ai:
                    pair_weights_ai[key] += 1

    adj: dict[str, set[str]] = defaultdict(set)
    edges = []
    for (a, b), w in pair_weights.items():
        edges.append({"s": a, "t": b, "w": w, "ai": pair_weights_ai.get((a, b), 0)})
        adj[a].add(b)
        adj[b].add(a)

    def clip(s: str, n: int = QUOTE_MAX) -> str:
        return s if len(s) <= n else s[:n] + "…"

    def thread_record(tid: str) -> dict:
        t = threads.get(tid, {})
        evs = evidence.get(tid, [])
        self_ev = next((e for e in evs if e[1] == "self"), evs[0] if evs else None)
        ast = assertions.get(tid, [])
        return {
            "tid": tid,
            "title": clip(t.get("title") or tid, 90),
            "date": (t.get("date") or "")[:10],
            "source": t.get("source") or "",
            "source_type": t.get("source_type") or "",
            "session": t.get("session") or "",
            "ref": self_ev[0] if self_ev else "",
            "quote": clip(self_ev[3]) if self_ev else "",
            "assertion": clip(ast[0][0]) if ast else "",
            "adoption": ast[0][1] if ast else "",
        }

    nodes = []
    for eid in selected:
        e = entities[eid]
        try:
            aliases = json.loads(e["aliases"])[:8]
        except Exception:
            aliases = []
        tids = sorted(entity_threads.get(eid, ()),
                      key=lambda t: (-(threads.get(t, {}).get("evidence_count") or 0), t))
        ai_tids_n = sorted(entity_ai_threads.get(eid, ()),
                           key=lambda t: (-(threads.get(t, {}).get("evidence_count") or 0), t))
        nodes.append({
            "id": eid,
            "name": e["name"],
            "kind": e["kind"],
            "status": e["status"],
            "degree": degree.get(eid, 0),
            "ai": len(entity_ai_threads.get(eid, ())),
            "links": len(adj[eid]),
            "aliases": aliases,
            "records": [thread_record(t) for t in tids[:RECORDS_PER_NODE]],
            "ai_records": [thread_record(t) for t in ai_tids_n[:RECORDS_PER_NODE]],
        })
    nodes.sort(key=lambda n: (-n["degree"], n["name"]))

    return {
        "meta": {
            "total_entities": len(entities),
            "total_threads": len(threads),
            "ai_threads": len(ai_tids),
            "shown_nodes": len(nodes),
            "shown_edges": len(edges),
            "ai_nodes": sum(1 for n in nodes if n["ai"]),
            "ai_edges": sum(1 for e in edges if e["ai"]),
            "covered_threads": used_threads,
        },
        "nodes": nodes,
        "edges": edges,
    }


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>THE SECOND BRAIN · 神经星野</title>
<style>
  :root {
    --bg: #060912;
    --panel: rgba(10, 16, 28, 0.94);
    --border: rgba(120, 180, 235, 0.2);
    --text: #e4eefc;
    --muted: #7f97b8;
    --person: #5aa9ff;
    --self: #ff4d9d;
    --project: #f2b45c;
    --topic: #45d6c5;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; overflow: hidden; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; }
  canvas { display: block; width: 100%; height: 100%; cursor: grab; }
  canvas.dragging { cursor: grabbing; }
  .panel { position: fixed; background: var(--panel); border: 1px solid var(--border); border-radius: 12px; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  #top { top: 16px; left: 16px; padding: 14px 18px; min-width: 268px; }
  #top .brand { display: flex; align-items: center; gap: 9px; }
  #pulse { width: 8px; height: 8px; border-radius: 50%; background: var(--topic);
    box-shadow: 0 0 12px var(--topic); animation: breathe 2.8s ease-in-out infinite; }
  @keyframes breathe { 0%,100% { opacity: 0.45; transform: scale(0.85); } 50% { opacity: 1; transform: scale(1.25); } }
  #top h1 { margin: 0; font-size: 14px; font-weight: 600; letter-spacing: 2.1px; }
  #top .sub { font-size: 11px; color: var(--muted); letter-spacing: 1.2px; margin-top: 4px; }
  #stats { display: flex; gap: 15px; margin-top: 13px; padding-top: 11px; border-top: 1px solid var(--border); }
  #stats div { font-size: 11px; color: var(--muted); letter-spacing: 0.4px; }
  #stats b { display: block; font-size: 17px; font-weight: 500; color: var(--text); margin-top: 2px;
    font-variant-numeric: tabular-nums; }
  #controls { top: 16px; right: 16px; padding: 12px 14px; width: 240px; }
  .row { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
  .row:last-child { margin-bottom: 0; }
  input[type=search] { flex: 1; min-width: 0; background: rgba(255,255,255,0.04); color: var(--text);
    border: 1px solid var(--border); border-radius: 7px; padding: 7px 10px; font-size: 12px; outline: none; }
  input[type=search]:focus { border-color: var(--person); }
  button { background: rgba(255,255,255,0.04); color: var(--text); border: 1px solid var(--border);
    border-radius: 7px; padding: 6px 10px; font-size: 12px; cursor: pointer; }
  button:hover { background: rgba(255,255,255,0.11); }
  .views { display: flex; gap: 4px; background: rgba(255,255,255,0.04); padding: 3px; border-radius: 8px; }
  .views button { flex: 1; border: none; background: transparent; color: var(--muted); padding: 6px 4px; font-size: 11px; }
  .views button.on { background: rgba(90,169,255,0.22); color: var(--text); }
  .toggles { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 9px; border-radius: 999px;
    border: 1px solid var(--border); font-size: 12px; cursor: pointer; user-select: none; opacity: 0.4; }
  .chip.on { opacity: 1; background: rgba(255,255,255,0.06); }
  .dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
  .slider { font-size: 12px; color: var(--muted); }
  .slider input { width: 100%; margin-top: 6px; accent-color: var(--person); }
  #detail { bottom: 16px; left: 16px; padding: 14px 16px; width: 360px; display: none;
    max-height: calc(100vh - 220px); overflow-y: auto; }
  #detail::-webkit-scrollbar { width: 5px; }
  #detail::-webkit-scrollbar-thumb { background: rgba(120,180,235,0.25); border-radius: 3px; }
  #detail .kind { font-size: 11px; letter-spacing: 0.8px; text-transform: uppercase; }
  #detail h2 { margin: 4px 0 10px; font-size: 16px; font-weight: 600; word-break: break-word; }
  #detail .kv { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted);
    padding: 4px 0; border-top: 1px solid rgba(120,180,235,0.12); }
  #detail .kv b { color: var(--text); font-weight: 500; font-variant-numeric: tabular-nums; }
  #detail .aliases { margin-top: 10px; font-size: 11px; color: var(--muted); line-height: 1.7; }
  #detail .aliases span { display: inline-block; background: rgba(255,255,255,0.06); border-radius: 4px;
    padding: 1px 6px; margin: 2px 4px 2px 0; color: var(--text); }
  .section-title { font-size: 11px; letter-spacing: 1px; color: var(--muted); margin: 14px 0 8px;
    padding-top: 10px; border-top: 1px solid var(--border); }
  .rec { border: 1px solid rgba(120,180,235,0.14); border-radius: 8px; padding: 8px 10px; margin-bottom: 6px;
    background: rgba(255,255,255,0.025); cursor: pointer; }
  .rec:hover { border-color: rgba(90,169,255,0.5); background: rgba(90,169,255,0.07); }
  .rec .head { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--text); }
  .rec .head span:last-child { color: var(--muted); font-size: 11px; white-space: nowrap; }
  .rec .quote { font-size: 11px; color: var(--muted); line-height: 1.55; margin-top: 5px; }
  .rec .body { display: none; margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border); }
  .rec.open .body { display: block; }
  .rec .body .label { font-size: 10px; color: var(--muted); letter-spacing: 0.6px; margin: 6px 0 3px; }
  .rec .body .val { font-size: 11px; color: var(--text); line-height: 1.6; word-break: break-all; }
  .rec .actions { display: flex; gap: 6px; margin-top: 9px; }
  .rec .actions button { font-size: 11px; padding: 4px 8px; }
  #legend { bottom: 16px; right: 16px; padding: 10px 14px; font-size: 11px; color: var(--muted); line-height: 1.8; }
  #legend .dot { display: inline-block; margin-right: 6px; }
  .hint { margin-top: 6px; border-top: 1px solid var(--border); padding-top: 6px; }
  #toast { position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%); font-size: 12px;
    background: rgba(20,34,56,0.95); border: 1px solid var(--border); border-radius: 8px;
    padding: 7px 14px; opacity: 0; transition: opacity 0.25s; pointer-events: none; }
  #toast.show { opacity: 1; }
  #exportModal { position: fixed; inset: 0; background: rgba(4,7,14,0.78); display: none;
    align-items: center; justify-content: center; z-index: 20; backdrop-filter: blur(6px); }
  #exportModal.show { display: flex; }
  #exportCard { background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 16px; max-width: 90vw; max-height: 88vh; display: flex; flex-direction: column; gap: 12px; }
  #exportCard .title { font-size: 14px; font-weight: 500; }
  #exportCard .tip { font-size: 11px; color: var(--muted); }
  #exportImg { max-width: 82vw; max-height: 68vh; object-fit: contain; border: 1px solid var(--border); border-radius: 8px; }
  #exportCard .actions { display: flex; gap: 8px; justify-content: flex-end; }
</style>
</head>
<body>
<canvas id="graph"></canvas>

<div id="top" class="panel">
  <div class="brand"><span id="pulse"></span><h1>THE SECOND BRAIN</h1></div>
  <div class="sub mono">NEURAL FIELD · L4 ENTITY GRAPH</div>
  <div id="stats"></div>
</div>

<div id="controls" class="panel">
  <div class="row views" id="views">
    <button data-mode="all">全库</button>
    <button data-mode="ai" class="on">AI 对话</button>
    <button data-mode="wechat">微信</button>
  </div>
  <div class="row">
    <input id="search" type="search" placeholder="定位实体…" autocomplete="off">
    <button id="fit" title="重置视角">重置</button>
  </div>
  <div class="row toggles" id="toggles"></div>
  <div class="row"><div class="chip" id="selfToggle"><span class="dot" style="background:var(--self)"></span><label>显示「我」</label></div></div>
  <div class="row slider">
    <div style="width:100%">最小关联线程 <span id="minDegVal">1</span>
      <input id="minDeg" type="range" min="1" max="30" value="1">
    </div>
  </div>
  <div class="row">
    <button id="png" style="flex:1">保存页面截图</button>
    <button id="reheat" style="flex:1">重新布局</button>
  </div>
</div>

<div id="detail" class="panel"></div>

<div id="legend" class="panel">
  <div><span class="dot" style="background:var(--self)"></span>我 · 枢纽</div>
  <div><span class="dot" style="background:var(--person)"></span>人物 · 561</div>
  <div><span class="dot" style="background:var(--project)"></span>项目 · 559</div>
  <div><span class="dot" style="background:var(--topic)"></span>高频主题 · 400</div>
  <div class="hint">拖拽节点 / 平移 · 滚轮缩放 · 点击实体回源数据</div>
</div>
<div id="toast"></div>
<div id="exportModal"><div id="exportCard">
  <div class="title">当前页面状态截图</div>
  <img id="exportImg" alt="当前页面状态截图">
  <div class="tip">按当前视口截图：星尘背景、实体、聚焦效果与全部可见面板均包含在内。可直接右键另存，或点下方按钮下载。</div>
  <div class="actions"><button id="exportClose">关闭</button><button id="exportDownload">下载 PNG</button></div>
</div></div>

<script>
const DATA = __GRAPH_DATA__;
const COLOR = { person: '#5aa9ff', project: '#f2b45c', topic: '#45d6c5' };
const PALETTE = [COLOR.person, COLOR.project, COLOR.topic, '#ff4d9d'];
function cidOf(n) { return n.id === 'person:self' ? 3 : KIND_ID[n.kind]; }
const STATUS = { raw: '自动归并 · 未审', wxid_grouped: '微信身份分组', normalized_merge: '规范化合并',
                 reviewed_merge: '人工复核合并', fixed: '人工固定' };
const canvas = document.getElementById('graph');
let ctx = canvas.getContext('2d');
let W = 0, H = 0, DPR = Math.min(window.devicePixelRatio || 1, 2), renderDpr = DPR;
let autoLow = false, slowFrames = 0, lastSwitch = 0, restoreTimer = null;
function applyDpr(d) {
  if (renderDpr === d || !W) return;
  renderDpr = d;
  canvas.width = Math.round(W * d); canvas.height = Math.round(H * d);
  ctx.setTransform(d, 0, 0, d, 0, 0);
  staticDirty = true;
  lastSwitch = performance.now();
}
let view = { x: 0, y: 0, k: 1 }, target = null;
let hover = null, selected = null, alpha = 1, t0 = performance.now();
const active = { person: true, project: true, topic: true };
let minDeg = 1, ripples = [], viewMode = 'ai', selfVisible = false;

const byId = new Map();
const nodes = DATA.nodes.map((d, i) => {
  const angle = i * 2.39996, radius = 20 + Math.sqrt(i) * 8;
  const n = { ...d, idx: i, x: Math.cos(angle) * radius, y: Math.sin(angle) * radius,
    vx: 0, vy: 0, r: 2.8 + Math.min(9, Math.sqrt(d.degree) * 0.72),
    phase: (i * 0.618) % 6.283, freq: 0.55 + ((i * 37) % 100) / 100,
    visible: true, edges: [] };
  byId.set(d.id, n);
  return n;
});
const edges = DATA.edges.map(e => {
  const a = byId.get(e.s), b = byId.get(e.t);
  const link = { a, b, w: e.w, ai: e.ai, seed: ((a.idx * 31 + b.idx * 17) % 100) / 100, visible: true };
  a.edges.push(link); b.edges.push(link);
  return link;
});
let visibleList = [], visibleEdges = [], flowList = [], baseLabels = [], focusLabels = [], focusInnerEdges = [];
let focusSet = null, focusNode = null, focusDirty = true, focusAlpha = 0, focusGrow = 0, frameCount = 0;
let staticLayer = null, staticDirty = true, lastStaticView = null, lastFrameView = null, idleTicks = 0;
const HUB_EDGE_CAP = 140;       // 枢纽节点最多渲染的高权重边，避免中心边雾
const FOCUS_NEIGHBOR_CAP = 32;  // 聚焦时最多点亮的高权重邻居
const DRAG_PULL = 0.045;        // 拖拽时弹簧拉扯强度（常规 0.018）
const DRAG_DAMP = 0.76;         // 拖拽时粘滞阻尼（常规 0.82，越小越粘）
const DRAG_ALPHA = 0.55;        // 拖拽期维持的布局推进强度

let bgTile = null, twinkles = [];
function resize() {
  W = window.innerWidth; H = window.innerHeight;
  renderDpr = autoLow ? 1 : DPR;
  canvas.width = Math.round(W * renderDpr); canvas.height = Math.round(H * renderDpr);
  ctx.setTransform(renderDpr, 0, 0, renderDpr, 0, 0);
  staticDirty = true;
  buildStars();
}
window.addEventListener('resize', resize);

function buildStars() {
  bgTile = document.createElement('canvas');
  bgTile.width = Math.max(1, Math.round(W * 2)); bgTile.height = Math.max(1, Math.round(H));
  const g = bgTile.getContext('2d');
  g.fillStyle = '#cfe4ff';
  for (let i = 0; i < 560; i++) {
    g.globalAlpha = 0.12 + Math.random() * 0.35;
    const r = 0.4 + Math.random() * 1.0;
    g.fillRect(Math.random() * bgTile.width, Math.random() * H, r, r);
  }
  twinkles = [];
  for (let i = 0; i < 36; i++) {
    twinkles.push({ x: Math.random() * W, y: Math.random() * H, r: 0.8 + Math.random() * 0.9,
      a: 0.25 + Math.random() * 0.45, phase: Math.random() * 6.283, sp: 0.3 + Math.random() * 0.7 });
  }
}
function toScreen(x, y) { return { x: (x - view.x) * view.k + W / 2, y: (y - view.y) * view.k + H / 2 }; }
function toWorld(x, y) { return { x: (x - W / 2) / view.k + view.x, y: (y - H / 2) / view.k + view.y }; }
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg; el.classList.add('show');
  clearTimeout(toast._t); toast._t = setTimeout(() => el.classList.remove('show'), 1800);
}
function copy(text) {
  if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => toast('已复制')).catch(() => toast(text));
  else toast(text);
}
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }

function inMode(n) {
  if (n.id === 'person:self') {
    if (!selfVisible) return false;
    return viewMode !== 'wechat' || (n.degree - n.ai) > 0;
  }
  return viewMode === 'all' || (viewMode === 'ai' ? n.ai > 0 : n.ai === 0);
}
function applyFilter() {
  visibleList = [];
  for (const n of nodes) {
    n.visible = active[n.kind] && n.degree >= minDeg && inMode(n);
    if (n.visible) visibleList.push(n);
  }
  const selfNode = byId.get('person:self');
  let hubKeep = null;
  if (selfVisible && selfNode && selfNode.visible) {
    const cand = [];
    for (const e of selfNode.edges) {
      if (e.a.visible && e.b.visible && (viewMode !== 'ai' || e.ai > 0)) cand.push(e);
    }
    cand.sort((a, b) => (b.w * 3 + b.ai * 2) - (a.w * 3 + a.ai * 2));
    hubKeep = new Set(cand.slice(0, HUB_EDGE_CAP));
  }
  visibleEdges = [];
  for (const e of edges) {
    const ok = e.a.visible && e.b.visible && (viewMode !== 'ai' || e.ai > 0);
    const isHub = hubKeep && (e.a === selfNode || e.b === selfNode);
    e.visible = ok && (!isHub || hubKeep.has(e));
    if (e.visible) visibleEdges.push(e);
  }
  flowList = [];
  const cap = viewMode === 'ai' ? 180 : 160;
  for (const e of visibleEdges) {
    if (e.w >= 2 || e.ai >= 2) { flowList.push(e); if (flowList.length >= cap) break; }
  }
  alpha = 0.5;
  if (selected && !selected.visible) { selected = null; showDetail(null); }
  if (hover && !hover.visible) hover = null;
  focusDirty = true;
  staticDirty = true;
  if (selected) showDetail(selected);
}

function buildQuad(list) {
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const n of list) {
    if (n.x < minX) minX = n.x; if (n.x > maxX) maxX = n.x;
    if (n.y < minY) minY = n.y; if (n.y > maxY) maxY = n.y;
  }
  const size = Math.max(maxX - minX, maxY - minY, 100) + 20;
  const root = { x: minX - 10, y: minY - 10, size, mass: 0, cx: 0, cy: 0, body: null, kids: null };
  for (const n of list) insert(root, n);
  return root;
}
function insert(q, n) {
  q.mass++; q.cx += (n.x - q.cx) / q.mass; q.cy += (n.y - q.cy) / q.mass;
  if (!q.body && !q.kids) { q.body = n; return; }
  if (q.kids) { insertKid(q, n); return; }
  const old = q.body; q.body = null; q.kids = [null, null, null, null];
  insertKid(q, old); insertKid(q, n);
}
function insertKid(q, n) {
  const half = q.size / 2;
  const i = (n.x >= q.x + half ? 1 : 0) + (n.y >= q.y + half ? 2 : 0);
  let k = q.kids[i];
  if (!k) {
    k = { x: q.x + (i & 1) * half, y: q.y + ((i >> 1) & 1) * half, size: half,
          mass: 0, cx: 0, cy: 0, body: null, kids: null };
    q.kids[i] = k;
  }
  insert(k, n);
}
function repulse(q, n, k, theta) {
  if (!q || q.mass === 0 || q.body === n) return;
  if (!q.kids) {
    const dx = n.x - q.body.x, dy = n.y - q.body.y;
    const d2 = dx * dx + dy * dy + 4, f = k * k / d2;
    n.vx += dx / Math.sqrt(d2) * f; n.vy += dy / Math.sqrt(d2) * f;
    return;
  }
  const dx = n.x - q.cx, dy = n.y - q.cy, d = Math.hypot(dx, dy) + 0.001;
  if (q.size / d < theta) {
    const f = q.mass * k * k / (d * d + 4);
    n.vx += dx / d * f; n.vy += dy / d * f;
  } else {
    for (const c of q.kids) if (c) repulse(c, n, k, theta);
  }
}

function physicsStep(now, full) {
  const list = visibleList;
  if (list.length < 2) return;
  if (full) {
    const dragging = dragNode !== null;
    const k = Math.min(78, 560 / Math.sqrt(list.length));
    const tree = buildQuad(list);
    for (const n of list) {
      repulse(tree, n, k, 0.85);
      n.vx -= n.x * 0.012; n.vy -= n.y * 0.012;
      n.vx += Math.sin(now * 0.00035 + n.phase) * 0.015;
      n.vy += Math.cos(now * 0.00031 + n.phase * 1.3) * 0.015;
    }
    // 拖拽时保留弹簧力，但只作用于非拖拽端：拉扯沿边一路传导，形成粘滞的整图牵引
    for (const e of visibleEdges) {
      const dx = e.b.x - e.a.x, dy = e.b.y - e.a.y, d = Math.hypot(dx, dy) + 0.001;
      const rest = 46 + Math.min(46, (e.a.degree + e.b.degree) * 0.5);
      const stiff = dragging ? DRAG_PULL : 0.018 * (1 + Math.min(e.w, 4) * 0.12);
      const f = (d - rest) * stiff;
      const fx = dx / d * f, fy = dy / d * f;
      if (e.a !== dragNode) { e.a.vx += fx; e.a.vy += fy; }
      if (e.b !== dragNode) { e.b.vx -= fx; e.b.vy -= fy; }
    }
    for (const n of list) {
      if (n === dragNode) { n.vx = n.vy = 0; continue; }
      n.vx *= dragging ? DRAG_DAMP : 0.82; n.vy *= dragging ? DRAG_DAMP : 0.82;
      const speed = Math.hypot(n.vx, n.vy);
      if (speed > 14) { n.vx *= 14 / speed; n.vy *= 14 / speed; }
      n.x += n.vx * alpha; n.y += n.vy * alpha;
    }
  } else {
    for (const n of list) {
      if (n === dragNode) continue;
      n.x += Math.sin(now * 0.00035 + n.phase) * 0.011;
      n.y += Math.cos(now * 0.00031 + n.phase * 1.3) * 0.011;
    }
  }
}

function tick(now, dt) {
  frameCount++;
  const targetFocus = selected ? 1 : 0;
  focusAlpha += (targetFocus - focusAlpha) * Math.min(1, dt * 0.014);
  if (focusAlpha < 0.002) focusAlpha = 0;
  if (focusAlpha > 0.998) focusAlpha = 1;
  if (targetFocus) focusGrow = Math.min(1, focusGrow + dt / 280);
  else focusGrow = Math.max(0, focusGrow - dt / 180);
  if (dragNode) alpha = Math.max(alpha, DRAG_ALPHA);
  physicsStep(now, alpha > 0.065 || dragNode !== null);
  alpha = Math.max(0.04, alpha * 0.985);
  if (target) {
    const e = Math.min(1, dt * 0.012);
    view.x += (target.x - view.x) * e;
    view.y += (target.y - view.y) * e;
    view.k += (target.k - view.k) * e;
    if (Math.abs(view.x - target.x) < 0.3 && Math.abs(view.y - target.y) < 0.3 && Math.abs(view.k - target.k) < 0.003) target = null;
  }
  if (!panning && (Math.abs(panV.x) > 0.02 || Math.abs(panV.y) > 0.02)) {
    view.x -= panV.x * dt / 16; view.y -= panV.y * dt / 16;
    panV.x *= 0.9; panV.y *= 0.9;
  }
  let w = 0;
  for (let i = 0; i < ripples.length; i++) {
    ripples[i].life -= 0.022 * dt / 16;
    if (ripples[i].life > 0) ripples[w++] = ripples[i];
  }
  ripples.length = w;
}

const glow = new Map(), KIND_ID = { person: 0, project: 1, topic: 2 };
function sprite(cid, r, big) {
  const key = (cid * 2 + (big ? 1 : 0)) * 64 + r;
  const hit = glow.get(key);
  if (hit) return hit;
  const s = Math.ceil(r * (big ? 3.6 : 2.6)), c = document.createElement('canvas');
  c.width = s; c.height = s;
  const g = c.getContext('2d');
  const grad = g.createRadialGradient(s / 2, s / 2, 0, s / 2, s / 2, s / 2);
  grad.addColorStop(0, PALETTE[cid] + 'dd');
  grad.addColorStop(0.35, PALETTE[cid] + '55');
  grad.addColorStop(1, PALETTE[cid] + '00');
  g.fillStyle = grad; g.fillRect(0, 0, s, s);
  g.fillStyle = PALETTE[cid];
  g.beginPath(); g.arc(s / 2, s / 2, r, 0, Math.PI * 2); g.fill();
  const sp = { canvas: c, size: s };
  glow.set(key, sp);
  return sp;
}

// 视口裁剪绘制：只画屏幕内的边、节点与标签
function paintScene(g, kk, ox, oy, sk, drawEdges = true) {
  g.fillStyle = '#060912'; g.fillRect(0, 0, W, H);
  if (drawEdges) {
    g.strokeStyle = 'rgba(110,160,225,0.13)';
    g.lineWidth = Math.max(0.35, 0.65 * kk);
    g.beginPath();
    let drawn = 0;
    for (const e of visibleEdges) {
      const x1 = e.a.x * kk + ox, y1 = e.a.y * kk + oy;
      const x2 = e.b.x * kk + ox, y2 = e.b.y * kk + oy;
      if ((x1 < -40 && x2 < -40) || (x1 > W + 40 && x2 > W + 40) ||
          (y1 < -40 && y2 < -40) || (y1 > H + 40 && y2 > H + 40)) continue;
      g.moveTo(x1, y1); g.lineTo(x2, y2); drawn++;
    }
    if (drawn) g.stroke();
  }
  for (const n of visibleList) {
    const x = n.x * kk + ox, y = n.y * kk + oy;
    if (x < -60 || x > W + 60 || y < -60 || y > H + 60) continue;
    const sr = Math.max(4, Math.round(Math.max(2.2, n.r * sk)));
    const sp = sprite(cidOf(n), sr, n.degree >= 5 || n.ai >= 3);
    g.drawImage(sp.canvas, x - sp.size / 2, y - sp.size / 2, sp.size, sp.size);
  }
  g.font = '12px -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif';
  g.textAlign = 'center'; g.textBaseline = 'alphabetic'; g.fillStyle = '#e4eefc';
  const placed = [];
  for (const n of baseLabels) {
    if (!n.visible) continue;
    const x = n.x * kk + ox, y = n.y * kk + oy;
    if (x < 0 || x > W || y < 0 || y > H) continue;
    const ty = y - Math.max(2.2, n.r * sk) - 8;
    let clash = false;
    for (const p of placed) if (Math.abs(p.x - x) < 96 && Math.abs(p.y - ty) < 15) { clash = true; break; }
    if (clash) continue;
    placed.push({ x, y: ty });
    g.fillText(n.name.length > 18 ? n.name.slice(0, 18) + '…' : n.name, x, ty);
  }
}
// 静止时生成一次屏幕空间场景缓存，之后每帧只合成位图 + 轻量动效
function rebuildStatic() {
  if (!W || !H) return;
  if (!staticLayer) staticLayer = document.createElement('canvas');
  const cw = Math.round(W * renderDpr), ch = Math.round(H * renderDpr);
  if (staticLayer.width !== cw || staticLayer.height !== ch) { staticLayer.width = cw; staticLayer.height = ch; }
  const g = staticLayer.getContext('2d');
  g.setTransform(renderDpr, 0, 0, renderDpr, 0, 0);
  const kk = view.k, ox = W / 2 - view.x * kk, oy = H / 2 - view.y * kk, sk = Math.sqrt(kk);
  paintScene(g, kk, ox, oy, sk, focusAlpha < 0.98);
  staticDirty = false;
  lastStaticView = { x: view.x, y: view.y, k: view.k, dpr: renderDpr };
}

function neighbours(n) {
  const s = new Set([n]);
  const es = [];
  for (const e of n.edges) if (e.visible) es.push(e);
  if (es.length <= FOCUS_NEIGHBOR_CAP) {
    for (const e of es) s.add(e.a === n ? e.b : e.a);
  } else {
    es.sort((a, b) => (b.w * 3 + b.ai * 2) - (a.w * 3 + a.ai * 2));
    for (let i = 0; i < FOCUS_NEIGHBOR_CAP; i++) s.add(es[i].a === n ? es[i].b : es[i].a);
  }
  return s;
}
function rebuildFocus() {
  const f = selected;
  focusSet = f ? neighbours(f) : null;
  if (f !== focusNode) {
    focusNode = f;
    if (f) focusGrow = 0;
  }
  focusLabels = [];
  if (focusSet) {
    if (f && f.visible) focusLabels.push(f);
    const near = [];
    for (const n of focusSet) if (n.visible && n !== f) near.push(n);
    if (near.length > 24) {
      near.sort((a, b) => (b.ai - a.ai) || (b.degree - a.degree));
      near.length = 24;
    }
    near.forEach((n, i) => { n.revealDelay = Math.min(0.28, i * 0.022); focusLabels.push(n); });
    focusInnerEdges = [];
    if (focusSet.size > 2) {
      let i = 0;
      for (const e of visibleEdges) {
        if (e.a !== focusNode && e.b !== focusNode && focusSet.has(e.a) && focusSet.has(e.b)) {
          e.innerDelay = Math.min(0.34, 0.26 + (i % 6) * 0.02);
          focusInnerEdges.push(e);
          i++;
        }
      }
    }
  } else {
    focusInnerEdges = [];
  }
  baseLabels = [];
  if (viewMode === 'ai') {
    for (const n of visibleList) { if (n.ai >= 2) { baseLabels.push(n); if (baseLabels.length >= 40) break; } }
  } else {
    const seen = new Set();
    for (const n of visibleList) if (n.degree >= 110 && seen.size < 18) { seen.add(n); baseLabels.push(n); }
    for (const n of visibleList) if (n.ai >= 2 && !seen.has(n)) { seen.add(n); baseLabels.push(n); if (seen.size >= 38) break; }
  }
  focusDirty = false;
  staticDirty = true;
}

function draw(now) {
  const ts = (now - t0) / 1000;
  const kk = view.k, ox = W / 2 - view.x * kk, oy = H / 2 - view.y * kk, sk = Math.sqrt(kk);
  const moving = alpha > 0.065 || dragNode || target || panning
    || Math.abs(panV.x) > 0.02 || Math.abs(panV.y) > 0.02;
  const camMoved = lastFrameView && (lastFrameView.x !== view.x || lastFrameView.y !== view.y
    || lastFrameView.k !== view.k || lastFrameView.dpr !== renderDpr);
  lastFrameView = { x: view.x, y: view.y, k: view.k, dpr: renderDpr };
  // 运动期直接视口裁剪绘制；静止后生成一次缓存，之后每帧只合成位图 + 轻量动效
  if (moving || camMoved) {
    paintScene(ctx, kk, ox, oy, sk, focusAlpha < 0.98);
    staticDirty = true;
  } else {
    if (staticDirty || !staticLayer) rebuildStatic();
    ctx.drawImage(staticLayer, 0, 0, W, H);
    ctx.drawImage(bgTile, -((ts * 1.2) % W), 0, W * 2, H);
  }
  ctx.fillStyle = '#cfe4ff';
  for (const s of twinkles) {
    ctx.globalAlpha = s.a * (0.65 + 0.35 * Math.sin(ts * 1.2 + s.phase));
    ctx.fillRect((s.x + ts * s.sp * 1.6) % W, (s.y + ts * s.sp * 0.5) % H, s.r, s.r);
  }
  ctx.globalAlpha = 1;
  const focus = focusSet;
  // 聚焦时用一层半透明压暗静态层，避免重绘全部边与节点
  if (focusAlpha > 0.01) {
    ctx.fillStyle = `rgba(6,9,18,${(0.8 * focusAlpha).toFixed(3)})`;
    ctx.fillRect(0, 0, W, H);
  }
  if (focus && focusNode && focusAlpha > 0.01) {
    const fx = focusNode.x * kk + ox, fy = focusNode.y * kk + oy;
    ctx.strokeStyle = `rgba(130,195,255,${(0.58 * focusAlpha).toFixed(3)})`;
    ctx.lineWidth = Math.max(0.6, 1.05 * kk);
    ctx.beginPath();
    const heads = [];
    for (const n of focusSet) {
      if (!n.visible || n === focusNode) continue;
      const g = Math.max(0, Math.min(1, (focusGrow - (n.revealDelay || 0)) / 0.72));
      if (g <= 0) continue;
      const ease = 1 - Math.pow(1 - g, 3);
      const ex = fx + (n.x * kk + ox - fx) * ease, ey = fy + (n.y * kk + oy - fy) * ease;
      ctx.moveTo(fx, fy); ctx.lineTo(ex, ey);
      if (g < 1) heads.push({ x: ex, y: ey });
    }
    ctx.stroke();
    if (heads.length) {
      ctx.fillStyle = '#c6ecff';
      ctx.beginPath();
      for (const h of heads) { ctx.moveTo(h.x + 2, h.y); ctx.arc(h.x, h.y, 2, 0, Math.PI * 2); }
      ctx.fill();
    }
    if (focusInnerEdges.length) {
      ctx.strokeStyle = `rgba(130,195,255,${(0.46 * focusAlpha).toFixed(3)})`;
      ctx.lineWidth = Math.max(0.5, 0.85 * kk);
      ctx.beginPath();
      for (const e of focusInnerEdges) {
        const g = Math.max(0, Math.min(1, (focusGrow - (e.innerDelay || 0)) / 0.62));
        if (g <= 0) continue;
        const ease = 1 - Math.pow(1 - g, 3);
        const x1 = e.a.x * kk + ox, y1 = e.a.y * kk + oy;
        const x2 = e.b.x * kk + ox, y2 = e.b.y * kk + oy;
        ctx.moveTo(x1, y1);
        ctx.lineTo(x1 + (x2 - x1) * ease, y1 + (y2 - y1) * ease);
      }
      ctx.stroke();
    }
  }

  ctx.globalAlpha = 0.38 * (1 - focusAlpha) + 0.85 * focusAlpha;
  ctx.fillStyle = '#a8e6ff';
  ctx.beginPath();
  let fc = 0;
  for (const e of flowList) {
    if (++fc > 60) break;
    if (focus && focusAlpha > 0.9 && (!focus.has(e.a) || !focus.has(e.b))) continue;
    const u = (ts * (0.14 + e.w * 0.02) + e.seed) % 1;
    const x = (e.a.x + (e.b.x - e.a.x) * u) * kk + ox;
    const y = (e.a.y + (e.b.y - e.a.y) * u) * kk + oy;
    if (x < -4 || x > W + 4 || y < -4 || y > H + 4) continue;
    ctx.moveTo(x + 1.25, y); ctx.arc(x, y, 1.25, 0, Math.PI * 2);
  }
  ctx.fill();
  ctx.globalAlpha = 1;

  for (const r of ripples) {
    const x = r.n.x * kk + ox, y = r.n.y * kk + oy;
    const rad = (r.base + (1 - r.life) * 52) * kk;
    ctx.strokeStyle = PALETTE[cidOf(r.n)];
    ctx.globalAlpha = Math.max(0, r.life) * 0.55;
    ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.arc(x, y, rad, 0, Math.PI * 2); ctx.stroke();
  }
  ctx.globalAlpha = 1;

  if (focus && focusAlpha > 0.01) {
    for (const n of focusSet) {
      if (!n.visible) continue;
      const x = n.x * kk + ox, y = n.y * kk + oy;
      if (x < -60 || x > W + 60 || y < -60 || y > H + 60) continue;
      const r = Math.max(2.2, n.r * sk * (1 + 0.065 * Math.sin(ts * n.freq + n.phase)));
      const sr = Math.max(4, Math.round(r));
      const sp = sprite(cidOf(n), sr, n.degree >= 5 || n.ai >= 3);
      ctx.globalAlpha = focusAlpha;
      ctx.drawImage(sp.canvas, x - sp.size / 2, y - sp.size / 2, sp.size, sp.size);
    }
    ctx.globalAlpha = 1;
  }
  // 生命感：仅重绘视口内枢纽节点的呼吸轨道环
  ctx.lineWidth = 0.7;
  for (const n of visibleList) {
    if (!(n.degree >= 110 || (viewMode === 'ai' && n.ai >= 3))) continue;
    const x = n.x * kk + ox, y = n.y * kk + oy;
    if (x < -40 || x > W + 40 || y < -40 || y > H + 40) continue;
    const r = Math.max(2.2, n.r * sk);
    ctx.strokeStyle = PALETTE[cidOf(n)];
    ctx.globalAlpha = (focus && !focus.has(n)) ? 0.05 : (0.28 * (1 - focusAlpha) + 0.1 * focusAlpha);
    ctx.beginPath(); ctx.arc(x, y, r + 5 + Math.sin(ts * 0.8 + n.phase) * 1.8, 0, Math.PI * 2); ctx.stroke();
  }
  const mark = selected || hover;
  if (mark && mark.visible && mark !== focusNode) {
    const x = mark.x * kk + ox, y = mark.y * kk + oy;
    const r = Math.max(2.2, mark.r * sk * (1 + 0.065 * Math.sin(ts * mark.freq + mark.phase)));
    ctx.globalAlpha = 1; ctx.strokeStyle = '#e8f5ff'; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.arc(x, y, r + 4, 0, Math.PI * 2); ctx.stroke();
  }
  ctx.globalAlpha = 1;
  if (focusAlpha > 0.02) {
    ctx.font = '12px -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif';
    ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic'; ctx.fillStyle = '#e4eefc';
    ctx.globalAlpha = focusAlpha;
    const placed = [];
    for (const n of focusLabels) {
      if (!n.visible) continue;
      const x = n.x * kk + ox, y = n.y * kk + oy;
      if (x < 0 || x > W || y < 0 || y > H) continue;
      const ty = y - Math.max(2.2, n.r * sk) - 8;
      let clash = false;
      for (const p of placed) if (Math.abs(p.x - x) < 96 && Math.abs(p.y - ty) < 15) { clash = true; break; }
      if (clash) continue;
      placed.push({ x, y: ty });
      ctx.fillText(n.name.length > 18 ? n.name.slice(0, 18) + '…' : n.name, x, ty);
    }
    ctx.globalAlpha = 1;
  }
}

let lastFrame = performance.now(), pendingHover = null, hoverDirty = false;
function frame(now) {
  const dt = Math.min(48, Math.max(1, now - lastFrame));
  lastFrame = now;
  if (hoverDirty) {
    hoverDirty = false;
    const next = pick(pendingHover.x, pendingHover.y);
    if (next !== hover) {
      hover = next;
      canvas.style.cursor = hover ? 'pointer' : (panning ? 'grabbing' : 'grab');
    }
  }
  if (focusDirty) rebuildFocus();
  tick(now, dt);
  draw(now);
  const busy = alpha > 0.065 || dragNode || target || panning
    || Math.abs(panV.x) > 0.02 || Math.abs(panV.y) > 0.02
    || Math.abs(focusAlpha - (selected ? 1 : 0)) > 0.01
    || (selected && focusGrow < 1) || ripples.length > 0 || staticDirty;
  if (busy && dt > 22) slowFrames++; else slowFrames = Math.max(0, slowFrames - 1);
  if (busy && slowFrames >= 10 && renderDpr > 1 && now - lastSwitch > 1200) {
    const next = renderDpr > 1.5 ? 1.5 : 1;
    applyDpr(next); slowFrames = 0;
    if (next === 1) autoLow = true;
  }
  if (busy) { idleTicks = 0; requestAnimationFrame(frame); }
  else { idleTicks++; if (idleTicks >= 2) setTimeout(() => requestAnimationFrame(frame), 33); else requestAnimationFrame(frame); }
}

let dragNode = null, panning = false, moved = false, last = { x: 0, y: 0 }, panV = { x: 0, y: 0 };
function pick(sx, sy) {
  let best = null, bestD = Infinity;
  const kk = view.k, ox = W / 2 - view.x * kk, oy = H / 2 - view.y * kk, sk = Math.sqrt(kk);
  for (const n of visibleList) {
    const x = n.x * kk + ox, y = n.y * kk + oy;
    const hit = Math.max(8, n.r * sk + 5);
    const dx = x - sx, dy = y - sy;
    if (Math.abs(dx) > hit || Math.abs(dy) > hit) continue;
    const d2 = dx * dx + dy * dy;
    if (d2 < hit * hit && d2 < bestD) { best = n; bestD = d2; }
  }
  return best;
}
function focusOn(n) {
  const near = neighbours(n);
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const m of near) {
    if (!m.visible) continue;
    if (m.x < minX) minX = m.x; if (m.x > maxX) maxX = m.x;
    if (m.y < minY) minY = m.y; if (m.y > maxY) maxY = m.y;
  }
  if (!isFinite(minX)) { minX = maxX = n.x; minY = maxY = n.y; }
  const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
  const bw = Math.max(140, maxX - minX + 90), bh = Math.max(140, maxY - minY + 90);
  const availW = Math.max(260, W * 0.58), availH = Math.max(260, H * 0.60);
  const k = Math.max(0.45, Math.min(2.2, Math.min(availW / bw, availH / bh)));
  target = { x: cx, y: cy, k };
  ripples.push({ n, life: 1, base: Math.max(4, n.r) });
  focusDirty = true;
}
canvas.addEventListener('mousedown', e => {
  applyDpr(1); clearTimeout(restoreTimer);
  moved = false; target = null; panV.x = panV.y = 0;
  last = { x: e.clientX, y: e.clientY };
  const n = pick(e.clientX, e.clientY);
  if (n) { dragNode = n; n.vx = n.vy = 0; alpha = Math.max(alpha, DRAG_ALPHA); }
  else { panning = true; canvas.classList.add('dragging'); }
});
window.addEventListener('mousemove', e => {
  if (dragNode) {
    moved = true;
    const w = toWorld(e.clientX, e.clientY);
    dragNode.x = w.x; dragNode.y = w.y;
    return;
  }
  if (panning) {
    moved = true;
    const dx = (e.clientX - last.x) / view.k, dy = (e.clientY - last.y) / view.k;
    view.x -= dx; view.y -= dy;
    panV.x = dx; panV.y = dy;
    last = { x: e.clientX, y: e.clientY };
    return;
  }
  pendingHover = { x: e.clientX, y: e.clientY };
  hoverDirty = true;
});
window.addEventListener('mouseup', () => {
  if (!moved && dragNode) { selected = dragNode; showDetail(selected); focusOn(selected); focusDirty = true; }
  else if (panning && !moved) { selected = null; showDetail(null); focusDirty = true; }
  if (moved && dragNode) alpha = Math.max(alpha, 0.35);
  dragNode = null; panning = false; canvas.classList.remove('dragging');
  clearTimeout(restoreTimer);
  restoreTimer = setTimeout(() => { if (!autoLow) applyDpr(DPR); }, 200);
});
canvas.addEventListener('wheel', e => {
  e.preventDefault(); target = null;
  applyDpr(1); clearTimeout(restoreTimer);
  restoreTimer = setTimeout(() => { if (!autoLow) applyDpr(DPR); }, 220);
  const before = toWorld(e.clientX, e.clientY);
  const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
  view.k = Math.max(0.12, Math.min(6, view.k * factor));
  const after = toWorld(e.clientX, e.clientY);
  view.x += before.x - after.x; view.y += before.y - after.y;
}, { passive: false });

function showDetail(n) {
  const el = document.getElementById('detail');
  if (!n) { el.style.display = 'none'; return; }
  el.style.display = 'block';
  const color = PALETTE[cidOf(n)];
  const aliasHtml = n.aliases.length ? '<div class="aliases">别名：' +
    n.aliases.map(a => '<span>' + esc(a) + '</span>').join('') + '</div>' : '';
  const recs = viewMode === 'ai' && (n.ai_records || []).length ? n.ai_records : (n.records || []);
  const recHtml = recs.map((r, i) => {
    const cmd = 'python run.py context "' + r.title.replace(/"/g, '') + '"';
    return '<div class="rec" data-i="' + i + '">' +
      '<div class="head"><span>' + esc(r.title) + '</span><span>' + esc(r.date) + ' · ' + esc(r.source) + '</span></div>' +
      '<div class="quote">' + esc(r.quote || r.assertion) + '</div>' +
      '<div class="body">' +
        (r.assertion ? '<div class="label">断言</div><div class="val">' + esc(r.assertion) + '</div>' : '') +
        (r.ref ? '<div class="label">原文定位 source_ref</div><div class="val mono">' + esc(r.ref) + '</div>' : '') +
        '<div class="label">会话 session_id</div><div class="val mono">' + esc(r.session) + '</div>' +
        '<div class="label">主线 thread_id</div><div class="val mono">' + esc(r.tid) + '</div>' +
        '<div class="actions">' +
          (r.ref ? '<button data-copy="' + esc(r.ref) + '">复制 source_ref</button>' : '') +
          '<button data-copy="' + esc(cmd) + '">复制检索命令</button>' +
        '</div>' +
      '</div></div>';
  }).join('');
  el.innerHTML = '<div class="kind" style="color:' + color + '">' + n.kind + ' · ' + esc(STATUS[n.status] || n.status) + '</div>' +
    '<h2>' + esc(n.name) + '</h2>' +
    '<div class="kv"><span>关联线程数</span><b>' + n.degree + '</b></div>' +
    '<div class="kv"><span>其中 AI 对话</span><b>' + n.ai + '</b></div>' +
    '<div class="kv"><span>共现实体数</span><b>' + n.links + '</b></div>' +
    aliasHtml +
    '<div class="section-title">数据回源 · 最近 ' + recs.length + ' 条主线</div>' +
    (recHtml || '<div class="quote">无关联线程记录</div>');
  el.querySelectorAll('.rec').forEach(card => {
    card.addEventListener('click', e => {
      if (e.target.closest('button')) return;
      card.classList.toggle('open');
    });
  });
  el.querySelectorAll('button[data-copy]').forEach(btn => {
    btn.addEventListener('click', e => { e.stopPropagation(); copy(btn.getAttribute('data-copy')); });
  });
}

document.getElementById('stats').innerHTML =
  '<div>活跃节点<b>' + DATA.meta.shown_nodes.toLocaleString() + '</b></div>' +
  '<div>神经突触<b>' + DATA.meta.shown_edges.toLocaleString() + '</b></div>' +
  '<div>AI 主线<b>' + DATA.meta.ai_threads.toLocaleString() + '</b></div>' +
  '<div>全库实体<b>' + DATA.meta.total_entities.toLocaleString() + '</b></div>';

document.querySelectorAll('#views button').forEach(btn => {
  btn.onclick = () => {
    viewMode = btn.getAttribute('data-mode');
    document.querySelectorAll('#views button').forEach(b => b.classList.toggle('on', b === btn));
    applyFilter();
    if (viewMode === 'ai') toast('AI 对话视角：' + DATA.meta.ai_nodes + ' 个关联实体 · ' + DATA.meta.ai_edges + ' 条共现边');
  };
});

const toggles = document.getElementById('toggles'), kindChips = {};
for (const kind of ['person', 'project', 'topic']) {
  const el = document.createElement('div');
  el.className = 'chip on';
  kindChips[kind] = el;
  el.innerHTML = '<span class="dot" style="background:' + COLOR[kind] + '"></span><label>' + kind + '</label>';
  el.onclick = () => { active[kind] = !active[kind]; el.classList.toggle('on', active[kind]); applyFilter(); };
  toggles.appendChild(el);
}
function syncSelfToggle() {
  const btn = document.getElementById('selfToggle');
  btn.classList.toggle('on', selfVisible);
  btn.querySelector('label').textContent = selfVisible ? '隐藏「我」' : '显示「我」';
}
document.getElementById('selfToggle').onclick = function () {
  const prevAlpha = alpha;
  selfVisible = !selfVisible;
  if (selfVisible && !active.person) { active.person = true; kindChips.person.classList.add('on'); }
  syncSelfToggle();
  applyFilter();
  alpha = Math.min(alpha, prevAlpha);
};
syncSelfToggle();
document.getElementById('minDeg').oninput = e => {
  minDeg = Number(e.target.value);
  document.getElementById('minDegVal').textContent = minDeg;
  applyFilter();
};
document.getElementById('fit').onclick = () => { target = { x: 0, y: 0, k: 1 }; };
document.getElementById('reheat').onclick = () => { alpha = 1; };
function rr(g, x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  g.beginPath(); g.moveTo(x + r, y);
  g.arcTo(x + w, y, x + w, y + h, r);
  g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r);
  g.arcTo(x, y, x + w, y, r);
  g.closePath();
}
function paintPanelChrome(g, el) {
  const r = el.getBoundingClientRect();
  if (r.width < 1 || r.height < 1 || el.offsetParent === null) return;
  const cs = getComputedStyle(el);
  g.fillStyle = cs.backgroundColor || 'rgba(10,16,28,0.78)';
  g.strokeStyle = cs.borderColor || 'rgba(120,160,220,0.18)';
  g.lineWidth = 1;
  rr(g, r.left, r.top, r.width, r.height, parseFloat(cs.borderRadius) || 10);
  g.fill(); g.stroke();
}
function paintPages(g) {
  const panelIds = ['top', 'controls', 'detail', 'legend'];
  const panels = panelIds.map(id => document.getElementById(id)).filter(Boolean);
  for (const p of panels) paintPanelChrome(g, p);
  const widgets = document.querySelectorAll('#controls button, #controls .chip, #controls input, #detail button, #detail .chip');
  for (const el of widgets) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1 || el.offsetParent === null) continue;
    const cs = getComputedStyle(el);
    g.fillStyle = cs.backgroundColor;
    g.strokeStyle = cs.borderColor;
    g.lineWidth = 0.8;
    rr(g, r.left, r.top, r.width, r.height, parseFloat(cs.borderRadius) || 6);
    g.fill(); g.stroke();
  }
  g.textAlign = 'left';
  for (const root of panels) {
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let t;
    while ((t = walk.nextNode())) {
      const txt = t.nodeValue && t.nodeValue.replace(/\s+/g, ' ').trim();
      if (!txt) continue;
      const parent = t.parentElement;
      if (!parent || parent.closest('svg')) continue;
      const cs = getComputedStyle(parent);
      if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
      const range = document.createRange();
      range.selectNodeContents(t);
      g.font = cs.font;
      g.fillStyle = cs.color;
      g.textBaseline = 'middle';
      for (const box of range.getClientRects()) {
        if (box.width < 1 || box.height < 1) continue;
        if (box.bottom < 0 || box.top > H || box.right < 0 || box.left > W) continue;
        g.fillText(txt, box.left, box.top + box.height / 2);
      }
    }
  }
}
function buildExportDataUrl() {
  const scale = Math.min(2, DPR || 1);
  const c = document.createElement('canvas');
  c.width = Math.round(W * scale); c.height = Math.round(H * scale);
  const g = c.getContext('2d');
  g.setTransform(scale, 0, 0, scale, 0, 0);
  g.beginPath(); g.rect(0, 0, W, H); g.clip();
  const prev = ctx;
  ctx = g;
  try { draw(performance.now()); } finally { ctx = prev; }
  paintPages(g);
  return c.toDataURL('image/png');
}
let exportUrl = null;
document.getElementById('png').onclick = () => {
  exportUrl = buildExportDataUrl();
  if (!exportUrl) return;
  document.getElementById('exportImg').src = exportUrl;
  document.getElementById('exportModal').classList.add('show');
};
document.getElementById('exportDownload').onclick = () => {
  if (!exportUrl) return;
  const a = document.createElement('a');
  a.download = 'the-second-brain-page.png'; a.href = exportUrl; a.click();
};
document.getElementById('exportClose').onclick = () =>
  document.getElementById('exportModal').classList.remove('show');
document.getElementById('exportModal').onclick = e => {
  if (e.target.id === 'exportModal') e.currentTarget.classList.remove('show');
};
document.getElementById('search').oninput = e => {
  const q = e.target.value.trim().toLowerCase();
  if (!q) return;
  const self = byId.get('person:self');
  if (!selfVisible && self && self.name.toLowerCase() === q
      && (viewMode !== 'wechat' || (self.degree - self.ai) > 0)) {
    selfVisible = true;
    if (!active.person) { active.person = true; kindChips.person.classList.add('on'); }
    syncSelfToggle(); applyFilter();
    selected = self; showDetail(self); focusOn(self);
    return;
  }
  let hit = nodes.find(n => n.visible && n.name.toLowerCase().includes(q));
  if (!hit && !selfVisible) {
    if (self && self.name.toLowerCase().includes(q) && (viewMode !== 'wechat' || (self.degree - self.ai) > 0)) {
      selfVisible = true;
      if (!active.person) { active.person = true; kindChips.person.classList.add('on'); }
      syncSelfToggle(); applyFilter();
      hit = self;
    }
  }
  if (hit) { selected = hit; showDetail(hit); focusOn(hit); }
};
applyFilter();
resize();
for (let i = 0; i < 45; i++) physicsStep(performance.now(), true);
alpha = 0.35;
requestAnimationFrame(frame);
</script>
</body>
</html>
"""


def main() -> None:
    graph = load_graph()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(graph, ensure_ascii=False, separators=(",", ":"))
    OUT.write_text(HTML.replace("__GRAPH_DATA__", payload), encoding="utf-8")
    m = graph["meta"]
    recs = sum(len(n["records"]) for n in graph["nodes"])
    print(f"生成 {OUT} ({OUT.stat().st_size / 1024:.0f} KB)")
    print(f"展示 {m['shown_nodes']}/{m['total_entities']} 实体，{m['shown_edges']} 条共现边，"
          f"内联 {recs} 条数据回源记录，覆盖 {m['covered_threads']}/{m['total_threads']} 线程")


if __name__ == "__main__":
    main()
