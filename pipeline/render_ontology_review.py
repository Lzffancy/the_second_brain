"""Export an offline, read-only ontology review, with no browser scripting."""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from html import escape
from pathlib import Path

LABELS = {
    "about_topic": "关于主题", "about_project": "关于项目", "participates_in": "参与讨论",
    "supported_by": "原话支持", "event": "经历／事件", "claim": "看法", "question": "问题",
    "decision": "决定", "preference": "偏好", "open_loop": "未决事项", "relation": "关系",
    "profile_fact": "个人信息", "person": "人物", "topic": "主题", "project": "项目",
}

STYLE = """
:root{--bg:#f4f5f0;--paper:#fffef9;--ink:#192c25;--muted:#53665e;--line:#d6dfd6;--green:#205846;--mint:#e5f1e7;--ochre:#805124;--sand:#f7ecdc;--sky:#e9f0f7}
*{box-sizing:border-box}body{margin:0;font:14px/1.6 system-ui,'Microsoft YaHei',sans-serif;background:var(--bg);color:var(--ink)}h1,h2,h3,h4,p{margin:0}a{color:var(--green)}.wrap{max-width:1540px;margin:auto;padding-inline:clamp(14px,3vw,40px)}header{background:var(--paper);border-bottom:1px solid var(--line)}.top,.lede{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}.top{padding-block:19px}.lede{margin-top:17px}.eyebrow{color:var(--green);font-size:11px;font-weight:700;letter-spacing:.1em}h1{font-size:clamp(23px,3vw,32px)}.lede h2{font-size:20px}.muted,.loc{color:var(--muted)}.badge{background:var(--mint);color:var(--green);padding:4px 9px;border-radius:6px;font-size:12px}.stats{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;padding:0;margin:12px 0 16px;list-style:none}.panel,.stats li{background:var(--paper);border:1px solid var(--line);border-radius:11px;min-width:0}.stats li{padding:7px 12px;color:var(--muted);font-size:12px}.stats strong{display:block;color:var(--ink);font-size:23px}.workspace{display:grid;grid-template-columns:minmax(165px,1fr) minmax(0,5.4fr);gap:12px;align-items:start}.panel-top{padding:11px 14px;border-bottom:1px solid var(--line)}.panel-top h2,.panel-top h3{font-size:15px}.panel-top p{font-size:12px}.nav-list,.detail-body{padding:10px 12px}.nav-list{display:grid;gap:6px}.pick{position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden;white-space:nowrap}.nav-btn{display:block;cursor:pointer;border:1px solid var(--line);border-radius:7px;padding:7px 9px;overflow-wrap:anywhere}.nav-btn span{display:block;color:var(--muted);font-size:11px}.nav-btn:hover,.nav-btn.active{border-color:var(--green)}.views{min-width:0;display:grid;gap:14px}.thread-view{min-width:0;display:grid;grid-template-columns:minmax(0,1.7fr) minmax(230px,1fr);align-items:start;gap:11px;scroll-margin-top:12px}.legend{display:flex;gap:12px;flex-wrap:wrap;padding:7px 13px;color:var(--muted);font-size:11px}.sample{display:inline-block;width:16px;border-top:2px solid #608b77;vertical-align:middle;margin-right:4px}.sample.dash{border-top:2px dashed #a77c53}.graph-scroll{overflow:auto;background:#fbfcf7}.graph-scroll svg{display:block;width:100%;min-width:400px;height:auto}.axis{fill:var(--muted);font-size:13px}.edge{fill:none;stroke:#608b77;stroke-width:1.6}.edge.dashed{stroke:#a77c53;stroke-dasharray:5 4}.node{fill:white;stroke:var(--line)}.node.topic,.node.person,.node.project{fill:var(--sky);stroke:#a7bbcc}.node.center{fill:var(--mint);stroke:#8aa899}.node.branch{fill:var(--sand);stroke:#d4bda2}.node-title{fill:var(--ink);font-size:15px;font-weight:650}.node-tag{fill:var(--muted);font-size:12px}svg a:hover .node,svg a:focus-visible .node{stroke:var(--green);stroke-width:2.5}.graph-note,.warning{color:var(--muted);font-size:12px;padding:9px 13px}.graph-note{border-top:1px solid var(--line)}.warning{margin:12px 0;background:var(--sand);border-left:3px solid #a9835f}.record{padding:9px 0;scroll-margin-top:12px}.record+.record{border-top:1px solid var(--line)}.record:target{background:var(--mint);outline:2px solid var(--green);outline-offset:3px}.record h4{font-size:14px;overflow-wrap:anywhere}.type{display:inline-block;font-size:11px;padding:2px 7px;border-radius:4px;background:var(--sky);margin-bottom:4px}.type.branch{background:var(--sand);color:var(--ochre)}.summary{margin:4px 0 7px;overflow-wrap:anywhere}.evidence{border:1px solid var(--line);border-radius:7px;background:#fff;margin-top:6px;overflow-wrap:anywhere}.e-body,.evidence details{padding:6px 8px}.evidence details{border-top:1px solid var(--line)}.loc,.context{font-size:11px}.context,blockquote{white-space:pre-wrap}blockquote{margin:4px 0 0;border-left:2px solid #93b29f;padding-left:7px}.context{padding:4px}.context.anchor{background:var(--mint)}summary{cursor:pointer;color:var(--green)}.edge-list{margin-bottom:24px}.edge-list>summary{padding:9px 13px;font-weight:650}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left}td,th{padding:7px 12px;border-top:1px solid var(--line);font-size:12px}th{background:var(--mint)}td{overflow-wrap:anywhere}.empty{padding:10px;color:var(--muted)}
.overview-graph{overflow:auto;background:#f9fbf6}.overview-graph svg{display:block;width:100%;min-width:850px;height:auto}.root-box{fill:#214f41}.root-title{fill:#fff;font-size:18px;font-weight:700}.plan-edge{fill:none;stroke:#8b9c94;stroke-width:1.7;stroke-dasharray:5 4}.plan-edge.partial{stroke:#a27e51}.plan-edge.gap{stroke:#acb4b0}.module-box{fill:#e5f1e7;stroke:#83a695}.module-box.partial{fill:#f7ecdc;stroke:#b69a71}.module-box.gap{fill:#f0f2ef;stroke:#b8c1ba}.module-title{font-size:18px;font-weight:720;fill:#193c32}.module-cn{font-size:15px;fill:var(--ink)}.module-status{font-size:13px;fill:#5d654d}.actual-box{fill:#fff;stroke:#cbd8cc}.module-record{font-size:14px;font-weight:600;fill:var(--ink)}.overview-graph a:hover rect,.overview-graph a:focus-visible rect{stroke:#214f41;stroke-width:3}.coverage-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,196px),1fr));gap:8px;margin-block:11px 21px}.cover-card{padding:10px 13px;border:1px solid var(--line);background:var(--paper);border-radius:8px;scroll-margin-top:14px}.cover-card:target{outline:2px solid var(--green)}.cover-card h3{font-size:15px}.cover-card h3 span{display:block;font-size:12px;color:var(--muted)}.cover-card p{font-size:12px}.cover-card ul{padding-left:15px;margin:7px 0}.cover-card li{margin-bottom:5px}.cover-card li span{display:block;color:var(--muted);font-size:11px}.coverage{font-weight:700;margin-top:4px}.coverage.gap{color:var(--muted)}.coverage.partial{color:var(--ochre)}.coverage.solid{color:var(--green)}.review-heading{margin:12px 0;font-size:17px}.edge-list{margin-top:13px}
.entities-map{margin-block:12px}.entity-map-graph svg{min-width:650px}.entity-map-graph svg a text{pointer-events:none}.entity-schema{margin-block:10px}.entity-schema>summary{padding:10px 14px;font-weight:650}.entity-body{padding:0 13px 11px}.entity-types,.entity-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,225px),1fr));gap:8px;margin-bottom:12px}.entity-note{font-size:12px;margin-bottom:7px}.entity-schema p{font-size:12px}.props{margin:7px 0 0;font-size:12px}.props div{border-top:1px solid var(--line);padding-block:4px}.props dt{color:var(--green)}.props dd{margin:1px 0 0;word-break:break-word}.props.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:6px 12px}.top-nav{display:flex;gap:11px;flex-wrap:wrap;font-size:13px}.thread-view:target{outline:2px solid var(--green);outline-offset:3px}
@media(max-width:1050px){.thread-view{grid-template-columns:1fr}}@media(max-width:620px){.workspace{grid-template-columns:1fr}.stats{grid-template-columns:repeat(3,1fr)}.top{padding-block:12px}.nav-list{grid-template-columns:repeat(2,minmax(0,1fr))}}
"""


def h(value: object) -> str:
    return escape(str(value) if value is not None else "", quote=True)


def description(*values: object) -> str:
    return h(" · ".join(str(value) for value in values if value))


def read_db(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def build_snapshot(ontology: Path, messages: Path | None) -> dict:
    with closing(read_db(ontology)) as db:
        edges = [tuple(r) for r in db.execute("SELECT subject,predicate,object,source_thread_id FROM relation_edges ORDER BY predicate,subject,object")]
        entities = [dict(r) for r in db.execute("SELECT id,kind,canonical_name AS name,aliases_json,status,meta_json FROM entities ORDER BY kind,name")]
        for entity in entities:
            entity['aliases'] = json.loads(entity.pop('aliases_json'))
            entity['meta'] = json.loads(entity.pop('meta_json'))
        entity_by_id = {r["id"]: r for r in entities}
        threads = [dict(r) for r in db.execute("SELECT thread_id AS id,title,date,source_name FROM threads ORDER BY date,title,thread_id")]
        evidence = {r["id"]: dict(r, context=[], author=None) for r in db.execute("SELECT id,source_ref AS ref,speaker,time,quote FROM evidence ORDER BY time,id")}
        by_thread = defaultdict(list)
        for src, kind, obj, bound in edges:
            if kind in {"about_topic", "about_project", "participates_in"}:
                eid = src if kind == "participates_in" else obj
                if eid in entity_by_id:
                    by_thread[bound].append(dict(entity_by_id[eid], type=kind))
        for t in threads:
            tid = t["id"]
            t["links"] = by_thread[tid]
            t["assertions"] = []
            for a in db.execute("SELECT id,assertion_type AS type,text,speaker FROM assertions WHERE thread_id=? ORDER BY rowid", (tid,)):
                refs = [r[0] for r in db.execute("SELECT l.evidence_id FROM assertion_evidence l JOIN evidence e ON e.id=l.evidence_id WHERE l.assertion_id=? ORDER BY e.time,e.id", (a["id"],))]
                t["assertions"].append(dict(a, kind="assertion", refs=refs))
            t["branches"] = [dict(id=r["id"], title=r["title"], text=r["summary"], kind="branch", owner=r["owner"], refs=json.loads(r["evidence_ids_json"]))
                             for r in db.execute("SELECT id,title,summary,owner,evidence_ids_json FROM branches WHERE thread_id=? ORDER BY rowid", (tid,))]
    if messages:
        with closing(read_db(messages)) as db:
            for e in evidence.values():
                prefix, _, ident = e["ref"].partition(":")
                if prefix != "wechat" or not ident.isdecimal():
                    continue
                mid = int(ident)
                anchor = db.execute("SELECT sender_name,wxid,source_time FROM messages WHERE id=?", (mid,)).fetchone()
                if anchor is None:
                    continue
                e["author"] = anchor["sender_name"]
                ctx = db.execute("SELECT id,source_time,sender_name,text FROM messages WHERE wxid=? AND id BETWEEN ? AND ? AND substr(source_time,1,10)=? ORDER BY ts,id",
                                 (anchor["wxid"], mid-1, mid+1, anchor["source_time"][:10]))
                e["context"] = [dict(time=m["source_time"], by=m["sender_name"], text=m["text"], anchor=m["id"] == mid) for m in ctx]
    return dict(threads=threads, entities=entities, evidence=evidence, edges=edges,
                chat=" / ".join(sorted({t["source_name"] for t in threads if t["source_name"]})),
                dates=sorted({t["date"] for t in threads if t["date"]}))


def findings(thread: dict) -> list:
    return thread["assertions"] + thread["branches"]


def record_kind(row: dict) -> str:
    if row["kind"] == "branch":
        return "群友分支" if row["owner"] == "other" else "本人分支"
    return LABELS.get(row["type"], row["type"])


def node(x: int, y: float, width: int, title: str, tag: str, style: str, anchor: str = "") -> str:
    cap = (width - 24) // 15
    lines = [title[:cap]] if len(title) <= cap else [title[:cap], title[cap:2*cap] if len(title) <= 2*cap else title[cap:2*cap-1] + "…"]
    text = f'<text x="{x+10}" y="{y-12}" class="node-tag">{h(tag)}</text>'
    text += "".join(f'<text x="{x+10}" y="{y+7+i*16}" class="node-title">{h(line)}</text>' for i, line in enumerate(lines))
    g = f'<g><title>{h(title)}</title><rect x="{x}" y="{y-31}" width="{width}" height="62" rx="8" class="node {h(style)}"/>{text}</g>'
    return f'<a href="#{h(anchor)}" aria-label="查看证据：{h(title)}">{g}</a>' if anchor else g


def render_graph(thread: dict, index: int) -> str:
    links, records = thread["links"], findings(thread)
    height = max(210, 80 + 70 * max(len(links), len(records)))
    mid = height / 2 + 10
    def at(i: int, size: int) -> float:
        return mid + (i - (size-1)/2) * 70
    def edge(x: int, a: float, end: int, b: float, dashed: bool = False) -> str:
        m = (x + end) / 2
        return f'<path class="edge{" dashed" if dashed else ""}" d="M{x} {a} C{m} {a} {m} {b} {end} {b}"/>'
    paths = "".join(edge(192, at(i, len(links)), 231, mid) for i in range(len(links)))
    paths += "".join(edge(442, mid, 482, at(i, len(records)), True) for i in range(len(records)))
    boxes = "".join(node(14, at(i, len(links)), 178, link["name"], LABELS[link["type"]], link["kind"]) for i, link in enumerate(links))
    boxes += node(231, mid, 211, thread["title"], "当前讨论", "center")
    boxes += "".join(node(482, at(i, len(records)), 216, r.get("title") or r["text"], f'{record_kind(r)} · {len(r["refs"])} 条引文', r["kind"], f'record-{index}-{i}') for i, r in enumerate(records))
    return (f'<svg viewBox="0 0 712 {height}" aria-label="{h(thread["title"])}的知识组成图">'
            '<text x="14" y="22" class="axis">实体</text><text x="231" y="22" class="axis">讨论主线</text>'
            f'<text x="482" y="22" class="axis">提炼记录</text>{paths}{boxes}</svg>')


def render_evidence(e: dict) -> str:
    role = {"self": "我", "other_human": "群友"}.get(e["speaker"], e["speaker"])
    meta = description(e["author"] or role, e["time"], e["ref"])
    messages = "".join(f'<p class="context{" anchor" if m["anchor"] else ""}">{description(m["time"], m["by"])}\n{h(m["text"])}</p>' for m in e["context"])
    context = f'<details><summary>展开原消息及附近上下文</summary>{messages}</details>' if messages else ""
    return f'<div class="evidence" data-evidence-ref="{h(e["ref"])}"><div class="e-body"><p class="loc">{meta}</p><blockquote>{h(e["quote"])}</blockquote></div>{context}</div>'


def render_record(row: dict, index: int, offset: int, evidence: dict) -> str:
    branch = row["kind"] == "branch"
    own = row.get("speaker") == "self"
    category = record_kind(row)
    tag = category if branch else ("本人记录" if own else "他人记录") + " · " + category
    title = f'<h4>{h(row["title"])}</h4>' if branch else ""
    refs = "".join(render_evidence(evidence[key]) for key in row["refs"] if key in evidence)
    return (f'<article class="record" id="record-{index}-{offset}"><span class="type{" branch" if branch else ""}">{h(tag)}</span>'
            f'{title}<p class="summary">{h(row["text"])}</p>{refs or "<p class=muted>无可用引文。</p>"}</article>')


MODULES = (
    ("memory", "Memory", "历史记忆", "历史对话、经历、事实"),
    ("knowledge", "Knowledge", "知识", "概念、观点、方法、主题"),
    ("profile", "Profile", "个人状态", "当前状态、偏好、目标"),
    ("evolution", "Evolution", "演变", "观点变化、决策演进"),
    ("relationships", "Relationships", "人际关系", "人物、互动、关系"),
)


def module_audit(data: dict) -> dict:
    records = [(i, j, r) for i, t in enumerate(data["threads"]) for j, r in enumerate(findings(t))]
    evidence = data["evidence"]
    def entries(predicate):
        return [dict(anchor=f"record-{i}-{j}", title=r.get("title") or r["text"], kind=record_kind(r),
                     caption=data["threads"][i]["date"], refs=r["refs"]) for i, j, r in records if predicate(r)]
    memory = entries(lambda r: r.get("type") == "event" and r.get("speaker") == "self")
    knowledge = entries(lambda r: r.get("type") in {"claim", "question", "decision"})
    # A branch can surface a contribution. It is not an inferred person-to-person edge.
    knowledge += entries(lambda r: r.get("owner") == "other" and r.get("title"))
    profiles = entries(lambda r: r.get("type") in {"profile_fact", "preference"} and r.get("speaker") == "self")
    people = [x for x in data["entities"] if x["kind"] == "person"]
    interactions = []
    for i, j, r in records:
        if r.get("owner") != "other":
            continue
        authors = sorted({evidence[k]["author"] for k in r["refs"] if k in evidence and evidence[k].get("author")})
        interactions.append(dict(anchor=f"record-{i}-{j}", title=r["title"], kind="发言线索（非人物节点）",
                                 caption="、".join(authors) or data["threads"][i]["date"], refs=r["refs"]))
    return {
        "memory": dict(status="有记录", tone="solid", entries=memory, note="按时间回看本人自述与发生的交流。自述保留为自述，不自动升级为独立核实的事实。"),
        "knowledge": dict(status="有材料 · 未连齐", tone="partial", entries=knowledge,
                          note="本人问题和看法、他人解释或建议分别展示。并列到同一模块不是采纳关系，也不证明有明确的问答边。"),
        "profile": dict(status="有候选 · 未确认" if profiles else "目前无产出", tone="partial" if profiles else "gap", entries=profiles,
                        note="一次行为、评价或用过一个办法，不直接写入长期画像；需要明确主体、范围和时效。"),
        "evolution": dict(status="目前无产出", tone="gap", entries=[], note="此页只读 L2 本体库，不读取 L3 的结构化版本关系。检查变化请读记忆目录的 Evolution 索引。"),
        "relationships": dict(status="局部覆盖", tone="partial", entries=interactions,
                              note=f"库中有 {len(people)} 个正式人物实体；群友发言可回源，但不能据此建立好友、同事等关系边。"),
    }


def render_overview(data: dict) -> str:
    audit = module_audit(data)
    width, pitch, start = 1120, 219, 16
    lanes, paths, details = [], [], []
    for i, (key, title, cn, goal) in enumerate(MODULES):
        group = audit[key]
        x = start + i * pitch
        cx = x + 105
        paths.append(f'<path d="M560 64 V86 H{cx} V110" class="plan-edge {group["tone"]}"/>')
        lanes.append(f'<a href="#module-{key}" aria-label="{h(title + " " + cn)}"><rect x="{x}" y="110" width="210" height="94" rx="12" class="module-box {group["tone"]}"/>'
                     f'<text x="{x+13}" y="135" class="module-title">{h(title)}</text><text x="{x+13}" y="158" class="module-cn">{h(cn)}</text>'
                     f'<text x="{x+13}" y="184" class="module-status">{h(group["status"])}</text></a>')
        entries = group["entries"]
        if entries:
            paths.append(f'<path d="M{cx} 204 V228" class="plan-edge {group["tone"]}"/>')
            take = entries[:3]
            for n, e in enumerate(take):
                y = 228 + n*64
                label = e["title"]
                lanes.append(f'<a href="#{h(e["anchor"])}" aria-label="查看原话：{h(label)}"><title>{h(label)}</title><rect x="{x}" y="{y}" width="210" height="49" rx="7" class="actual-box"/>'
                             f'<text x="{x+9}" y="{y+17}" class="node-tag">{h(e["kind"])}</text><text x="{x+9}" y="{y+37}" class="module-record">{h(label[:13] + ("…" if len(label)>13 else ""))}</text></a>')
                if n:
                    paths.append(f'<path d="M{cx} {y-15} V{y}" class="plan-edge {group["tone"]}"/>')
            if len(entries) > len(take):
                lanes.append(f'<a href="#module-{key}" aria-label="查看全部记录"><text x="{x+5}" y="432" class="module-status">查看全部 {len(entries)} 条</text></a>')
        else:
            lanes.append(f'<text x="{x+10}" y="254" class="node-tag">没有可挂接的记录</text>')
        links = "".join(f'<li><a href="#{h(r["anchor"])}">{h(r["title"])}</a><span>{description(r["kind"],r["caption"])}</span></li>' for r in entries)
        details.append(f'<article class="cover-card" id="module-{key}"><h3>{h(title)}<span>{h(cn)}</span></h3><p class="muted">{h(goal)}</p><p class="coverage {group["tone"]}">{h(group["status"])}</p>'
                       f'{"<ul>"+links+"</ul>" if links else ""}<p class="muted">{h(group["note"])}</p></article>')
    return f'''<section class="panel overview" aria-label="五模块知识图谱"><div class="panel-top"><h2>五模块知识图谱</h2><p class="muted">从规划节点往下看本次输入的样本。点模块看所有挂接项，点记录直接去原话。</p></div>
    <div class="legend"><span><i class="sample dash"></i>规划映射，不写入本体</span><span>浅色记录卡：库内实际记录</span><span>灰框：样本暂未填入</span></div>
    <div class="overview-graph"><svg viewBox="0 0 {width} 453" aria-label="Personal OS 的五个规划模块与已入库数据对照">
    {''.join(paths)}<rect x="432" y="15" width="256" height="49" rx="12" class="root-box"/><text x="560" y="45" text-anchor="middle" class="root-title">Personal OS · 知识总图</text>{''.join(lanes)}</svg></div></section>
    <section class="coverage-grid" aria-label="模块详细对应">{''.join(details)}</section>'''


ENTITY_TYPES = (
    ("person", "Person", "现实中的人", "本人、私聊联系人；AI 和群聊会话都不是人。", "id、name、role、aliases"),
    ("topic", "Topic", "跨讨论复用的概念", "能把多条主线归到同一概念；不等于一次具体讨论。", "name、aliases、parent"),
    ("project", "Project", "持续推进的事项", "比如一次分享会筹备；不是所有聊天话题都要建项目。", "name、status、goal"),
)
ENTITY_FIELDS = (
    ("id", "库内标识，用它连接实体与讨论；不以昵称作为主键。"),
    ("kind", "实体类型：person、topic 或 project。"),
    ("canonical_name", "归一化后的展示名称。"),
    ("aliases_json", "已入库的别名列表；空数组表示本样本没有别名。"),
    ("status", "本表表示归并方式，如 fixed 或 raw；不是项目进度或事实准确率。"),
    ("meta_json", "附加字段，随类型而变；不等于一份完整人物画像。"),
)


def render_entity_map(data: dict) -> str:
    """Render nodes and only those edges actually stored as entity relations."""
    entities, threads = data['entities'], data['threads']
    eid_to_index = {e['id']: i for i, e in enumerate(entities)}
    tid_to_index = {t['id']: i for i, t in enumerate(threads)}
    left = [e for e in entities if e['kind'] == 'person']
    right = [e for e in entities if e['kind'] != 'person']
    height = max(290, 88 + 74 * max(len(left), len(threads), len(right)))
    mid = height / 2 + 8
    def position(i, count):
        return mid + (i - (count - 1) / 2) * 74
    ys = {t['id']: position(i, len(threads)) for i, t in enumerate(threads)}
    ls = {e['id']: position(i, len(left)) for i, e in enumerate(left)}
    rs = {e['id']: position(i, len(right)) for i, e in enumerate(right)}
    paths = []
    for src, kind, target, bound in data['edges']:
        if bound not in ys:
            continue
        if kind == 'participates_in' and src in ls:
            x1, y1, x2, y2 = 192, ls[src], 258, ys[bound]
        elif kind in {'about_topic', 'about_project'} and target in rs:
            x1, y1, x2, y2 = 514, ys[bound], 580, rs[target]
        else:
            continue
        m = (x1 + x2)/2
        paths.append(f'<path class="edge" marker-end="url(#entity-arrow)" d="M{x1} {y1} C{m} {y1} {m} {y2} {x2} {y2}"><title>{h(LABELS[kind])}</title></path>')
    nodes = ''.join(node(14, ls[e['id']], 178, e['name'], '人物实体', 'person', f'entity-{eid_to_index[e["id"]]}') for e in left)
    nodes += ''.join(node(258, ys[t['id']], 256, t['title'], t['date'] or '讨论主线', 'center', f'view-{tid_to_index[t["id"]]}') for t in threads)
    nodes += ''.join(node(580, rs[e['id']], 218, e['name'], LABELS.get(e['kind'], e['kind']) + '实体', e['kind'], f'entity-{eid_to_index[e["id"]]}') for e in right)
    return (f'<svg viewBox="0 0 812 {height}" aria-label="库中的人物、讨论与主题项目关系">'
            '<defs><marker id="entity-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M1 1L9 5L1 9" fill="none" stroke="#608b77"/></marker></defs>'
            '<text x="14" y="24" class="axis">人物实体</text><text x="258" y="24" class="axis">讨论主线（非实体表行）</text><text x="580" y="24" class="axis">主题或项目实体</text>'
            f'{"".join(paths)}{nodes}</svg>')


def render_entities(data: dict) -> str:
    counts = {kind: sum(e['kind'] == kind for e in data['entities']) for kind, *_ in ENTITY_TYPES}
    definitions = ''.join(f'<article class="cover-card"><h3>{h(en)} · {h(cn)}</h3><p>{h(note)}</p><p class="muted">规范字段：{h(fields)}</p><p class="coverage {"solid" if counts[kind] else "gap"}">本库：{counts[kind]} 个</p></article>' for kind, en, cn, note, fields in ENTITY_TYPES)
    fields = ''.join(f'<div><dt><code>{h(name)}</code></dt><dd>{h(note)}</dd></div>' for name, note in ENTITY_FIELDS)
    actual = []
    for i, entity in enumerate(data['entities']):
        meta = {k: v for k, v in entity['meta'].items() if k not in {'wxid'}}
        # Display generated IDs; never reproduce a contact's raw WeChat account ID in the HTML.
        shown_id = entity['id'] if entity['kind'] != 'person' or entity['id'] == 'person:self' else '已省略平台账号标识'
        cols = [('id',shown_id), ('kind',entity['kind']), ('canonical_name',entity['name']),
                ('aliases_json',json.dumps(entity['aliases'], ensure_ascii=False)), ('status',entity['status']),
                ('meta_json',json.dumps(meta, ensure_ascii=False))]
        rows = ''.join(f'<div><dt><code>{h(k)}</code></dt><dd>{h(v)}</dd></div>' for k,v in cols)
        actual.append(f'<article id="entity-{i}" class="cover-card entity-card"><h3>{h(entity["name"])}<span>{h(LABELS.get(entity["kind"],entity["kind"]))} · 实际入库值</span></h3><dl class="props">{rows}</dl></article>')
    return f'''<section class="panel overview entities-map" id="entities" aria-label="实体定义与实例"><div class="panel-top"><h2>实体图谱</h2><p class="muted">只画数据库已存的边。点实体查实际属性；点讨论查原话。群友昵称线索暂不画成人物节点。</p></div>
    <div class="legend"><span><i class="sample"></i>参与讨论、关于主题／项目</span><span>点节点查看对应记录</span></div><div class="overview-graph entity-map-graph">{render_entity_map(data)}</div></section>
    <details class="panel entity-schema" open><summary>实体怎么定义：类型与字段</summary><div class="entity-body"><div class="entity-types">{definitions}</div><p class="muted">规范定义不等于当前 SQLite 都有对应专列：主题父级、项目目标和项目进度不能凭空填。Session、主线、断言、证据等用各自的表，不计入下方实体数。</p><dl class="props fields">{fields}</dl></div></details>
    <h2 class="review-heading">实例与实际属性</h2><p class="muted entity-note">主题的 <code>usage_count</code> 统计标签在主线和断言中的出现次数，不是讨论次数或重要度；本人 <code>role=self</code> 不是人物画像。</p><div class="entity-cards">{''.join(actual) or '<p class="empty">库中没有已登记的实体。</p>'}</div>'''


def render_page(data: dict) -> str:
    threads, edges, evidence = data["threads"], data["edges"], data["evidence"]
    stats = [("实体", len(data["entities"])), ("讨论主线", len(threads)),
             ("本人记录", sum(a.get("speaker") == "self" for t in threads for a in t["assertions"])),
             ("群友分支", sum(b.get("owner") == "other" for t in threads for b in t["branches"])),
             ("证据引文", len(evidence)), ("已存关系边", len(edges))]
    metrics = "".join(f'<li><strong>{n}</strong>{h(label)}</li>' for label, n in stats)
    inputs = []
    navigation = []
    panels = []
    selectors = []
    titles = {entity["id"]: entity["name"] for entity in data["entities"]}
    titles.update({"evidence:" + key: e["ref"] + " · " + e["quote"] for key, e in evidence.items()})
    for i, t in enumerate(threads):
        key = f'pick-{i}'
        inputs.append(f'<input class="pick" type="radio" name="thread" id="{key}">')
        topics = [link["name"] for link in t["links"] if link["type"] == "about_topic"]
        navigation.append(f'<label class="nav-btn" for="{key}"><span>{description(t["date"], *topics)}</span><strong>{h(t["title"])}</strong></label>')
        selectors.append(f'#{key}:checked~.workspace .thread-view:not(#view-{i}){{display:none}}')
        records = findings(t)
        rendered = "".join(render_record(r, i, j, evidence) for j, r in enumerate(records))
        panels.append(f'''<section class="thread-view" id="view-{i}">
        <section class="panel"><div class="panel-top"><h3>知识组成图</h3><p class="muted">{h(t["title"])}</p></div>
        <div class="legend"><span><i class="sample"></i>已存实体关系</span><span><i class="sample dash"></i>记录属于主线</span></div>
        <div class="graph-scroll">{render_graph(t, i)}</div><p class="graph-note">点记录节点跳到对应证据。图不补造回复边或长期人际关系。</p></section>
        <section class="panel"><div class="panel-top"><h3>证据详情</h3><p class="muted">提炼结果、发言人及可回看的原话</p></div><div class="detail-body">{rendered or '<p class="empty">这条主线没有提炼记录。</p>'}</div></section></section>''')
        titles["thread:" + t["id"]] = t["title"]
        titles.update({"assertion:" + a["id"]: a["text"] for a in t["assertions"]})
    if threads:
        inputs.append('<input class="pick" type="radio" name="thread" id="pick-all" checked>')
        # Stable anchor targets must remain visible when navigating from the overview.
        selectors.append('.thread-view:target,.thread-view:has(.record:target){display:grid!important}')
        navigation.append('<label class="nav-btn" for="pick-all"><span>可用浏览器 Ctrl+F 全页查找</span><strong>显示全部主线</strong></label>')
    keys = [f'pick-{i}' for i in range(len(threads))] + (["pick-all"] if threads else [])
    for state, style in (("checked", "background:var(--mint);border-color:var(--green)"), ("focus-visible", "outline:2px solid var(--green);outline-offset:2px")):
        if keys:
            selectors.append(",".join(f'#{k}:{state}~.workspace label[for="{k}"]' for k in keys) + "{" + style + "}")
    table = "".join("<tr>" + "".join(f'<td>{h(value)}</td>' for value in (titles.get(src, src), LABELS.get(kind, kind), titles.get(dst, dst))) + "</tr>" for src, kind, dst, _ in edges)
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>知识结构审阅 · Personal OS</title><style>{STYLE}{''.join(selectors)}</style></head><body>
<header><div class="wrap top"><div><div class="eyebrow">PERSONAL OS / ONTOLOGY REVIEW</div><h1>知识结构审阅</h1></div><div class="badge">本地只读快照 · 不联网</div></div></header>
<main class="wrap"><div class="lede"><div><h2>{h(data['chat'] or '本体样本')}</h2><p class="muted">{description(' / '.join(data['dates']), f'{len(threads)} 条已入库主线')}</p></div><p class="muted">先对照规划看覆盖，再核对原话。</p></div>
<nav class="top-nav" aria-label="页内导航"><a href="#entities">实体与属性</a><a href="#modules">五模块覆盖</a><a href="#evidence-review">原话与入库关系</a></nav>
<ul class="stats" aria-label="数据库计数">{metrics}</ul>{render_entities(data)}
<div id="modules">{render_overview(data)}</div>
<h2 id="evidence-review" class="review-heading">原话核对与入库关系</h2>{''.join(inputs)}
<div class="workspace"><section class="panel"><div class="panel-top"><h2>讨论主线</h2><p class="muted">选择一条主线查看</p></div><div class="nav-list">{''.join(navigation) or '<p class="empty">库中无主线。</p>'}</div></section><div class="views">{''.join(panels)}</div></div>
<p class="warning">昵称出现在分支或原话中，不等于已经建立人物实体；两条消息同属一个话题，也不等于库中已保存谁回复了谁。</p>
<details class="panel edge-list"><summary>查看数据库关系边（{len(edges)} 条）</summary><div class="scroll"><table><thead><tr><th>起点</th><th>关系</th><th>终点</th></tr></thead><tbody>{table}</tbody></table></div></details></main></body></html>'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ontology", type=Path)
    parser.add_argument("--wechat-db", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.suffix.lower() != ".html" or not args.out.parent.is_dir():
        parser.error("输出须为现有目录下的 .html 文件")
    snapshot = build_snapshot(args.ontology, args.wechat_db)
    args.out.write_text(render_page(snapshot), encoding="utf-8")
    print(f"已导出 {len(snapshot['threads'])} 条讨论、{len(snapshot['evidence'])} 条引文、{len(snapshot['edges'])} 条边：{args.out}")


if __name__ == "__main__":
    main()
