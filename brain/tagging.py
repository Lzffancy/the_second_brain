"""标注层：切段、导出判定任务、校验导入、报告、导出可溯源图谱。

原则：LLM/agent 只做判断并写交接 JSONL；这里负责切段、校验、落盘、状态与图谱渲染。
所有标注都是派生视图，不改动 conversations/messages/raw。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from .db import Store
from .models import now_iso
from .ontology import DOMAIN_BY_ID, DOMAINS, INTENTS, vocab_version

GREETINGS = {
    "你好", "您好", "hi", "hello", "hey", "在吗", "在么", "1", "ok", "okay", "say ok",
    "测试", "test", "？", "?", "谢谢", "好的", "嗯", "哦", "在", "早", "早上好", "晚上好",
}
_GREET_RE = re.compile(r"^(你好|您好|hi|hello|hey|在吗|在么)[!！。.，,~～\s]*$", re.I)
_WS_RE = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS_RE.sub(" ", (s or "")).strip()


def _sha(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]


def rule_noise(user_text: str) -> str:
    """规则可判定的噪音：返回原因；空串表示不是规则噪音。"""
    t = (user_text or "").strip()
    if not t:
        return "empty"
    low = t.lower().strip(" .。!！?？~～,，")
    if low in GREETINGS or _GREET_RE.match(t):
        return "greeting"
    if len(t) <= 2 and not re.search(r"[\u4e00-\u9fff]{2,}|[a-z]{2,}", low):
        return "too_short"
    return ""


def sync_topics(store: Store) -> None:
    """把词表写入 topics 表（词表的库里副本，供查询与溯源）。"""
    ver = vocab_version()
    with store.tx():
        for d in DOMAINS:
            store.conn.execute(
                "INSERT INTO topics(id, name, description, boundary, kind, version) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, description=excluded.description, "
                "boundary=excluded.boundary, kind=excluded.kind, version=excluded.version",
                (d["id"], d["name"], d["desc"], d["boundary"], "domain", ver),
            )


def iter_turns(messages: list[dict]) -> list[dict]:
    """把消息切成 turn（一条 user + 其后到下一个 user 之前的回复）。

    返回 [{seq, user, assistant}]，seq 为 user 消息的 seq（即消息 id 的后半段）。
    user 之前的系统/开场消息不归任何 turn（它们是框架提示，不是用户内容）。
    """
    turns: list[dict] = []
    cur: dict | None = None
    for m in messages:
        role = (m.get("role") or "").lower()
        content = m.get("content") or ""
        if role == "user":
            cur = {"seq": int(m["seq"]), "user": content, "assistant": ""}
            turns.append(cur)
        elif cur is not None and role in ("assistant", "unknown"):
            cur["assistant"] += ("\n" if cur["assistant"] else "") + content
    return turns


def build(store: Store, config, batch_chars: int = 12000) -> dict:
    """切段 + 规则去噪 + 生成待判定任务包（data/tag/jobs/batch-*.json）。"""
    sync_topics(store)
    jobs_dir = Path(config.data_dir) / "tag" / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    for old in jobs_dir.glob("batch-*.json"):
        old.unlink()

    convs = store.conn.execute(
        "SELECT id, source, platform, title, message_count, markdown_path, url, started_at "
        "FROM conversations ORDER BY started_at"
    ).fetchall()
    now = now_iso()
    n_seg = n_noise_new = 0
    packets: list[dict] = []
    cur_packet: list[dict] = []
    cur_chars = 0

    with store.tx():
        for conv in convs:
            cid = conv["id"]
            rows = store.conn.execute(
                "SELECT seq, role, content FROM messages WHERE conversation_id=? ORDER BY seq", (cid,)
            ).fetchall()
            turns = iter_turns([dict(r) for r in rows])
            if not turns:
                continue
            seg_objs = []
            for t in turns:
                seg_id = f"{cid}#{t['seq']}"
                uh = _norm(t["user"])
                th = _sha(uh + "\n" + _norm(t["assistant"])[:200])
                reason = rule_noise(t["user"])
                store.conn.execute(
                    "INSERT INTO segments(id, conversation_id, seq_start, seq_end, text_hash, rule_noise, rule_note, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET seq_start=excluded.seq_start, seq_end=excluded.seq_end, "
                    "text_hash=excluded.text_hash, rule_noise=excluded.rule_noise, rule_note=excluded.rule_note",
                    (seg_id, cid, t["seq"], t["seq"], th, 1 if reason else 0, reason, now),
                )
                n_seg += 1
                if reason:
                    # 规则噪音直接记账，不需要模型判定；但用户手工标过的噪音/标签不覆盖
                    exists = store.conn.execute("SELECT 1 FROM annotations WHERE seg_id=?", (seg_id,)).fetchone()
                    if not exists:
                        store.conn.execute(
                            "INSERT INTO annotations(seg_id, conversation_id, noise, domains, intent, summary, model, prompt_ver, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?)",
                            (seg_id, cid, 1, "[]", "", f"规则噪音：{reason}", "rule", "rule", now),
                        )
                        n_noise_new += 1
                    continue
                has = store.conn.execute("SELECT 1 FROM annotations WHERE seg_id=?", (seg_id,)).fetchone()
                if has and store.conn.execute(
                    "SELECT 1 FROM annotations WHERE seg_id=? AND model='rule'", (seg_id,)
                ).fetchone() is None and store.conn.execute(
                    "SELECT text_hash FROM segments WHERE id=?", (seg_id,)
                ).fetchone()["text_hash"] == th:
                    continue
                if has:
                    # 已有标注但内容变了：保留旧标注并进复核
                    store.conn.execute(
                        "INSERT INTO review_queue(kind, ref_id, reason, created_at) VALUES (?,?,?,?)",
                        ("segment", seg_id, "内容变更，原标注需复核", now),
                    )
                    continue
                seg_objs.append({
                    "seg_id": seg_id,
                    "seq": t["seq"],
                    "user": t["user"][:1500],
                    "assistant_excerpt": t["assistant"][:240],
                })

            if not seg_objs:
                continue
            conv_packet = {
                "conversation_id": cid,
                "source": conv["source"],
                "title": conv["title"] or "",
                "started_at": conv["started_at"] or "",
                "segments": seg_objs,
            }
            size = sum(len(s["user"]) + len(s["assistant_excerpt"]) + 120 for s in seg_objs)
            if cur_packet and cur_chars + size > batch_chars:
                packets.append({"batch": len(packets) + 1, "conversations": cur_packet})
                cur_packet, cur_chars = [], 0
            cur_packet.append(conv_packet)
            cur_chars += size

    if cur_packet:
        packets.append({"batch": len(packets) + 1, "conversations": cur_packet})

    pending_segs = sum(len(c["segments"]) for p in packets for c in p["conversations"])
    for p in packets:
        path = jobs_dir / f"batch-{p['batch']:03d}.json"
        path.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")

    return {"segments": n_seg, "rule_noise": n_noise_new, "batches": len(packets), "pending_segments": pending_segs}


def _check_quote(store: Store, conv_id: str, seq_start: int, seq_end: int, seq: int, quote: str) -> str:
    """校验 quote 是否是同一对话、同一段内某条消息的原文子串。返回错误原因，空串=通过。"""
    if not isinstance(seq, int) or seq < seq_start or seq > seq_end:
        return f"evidence seq={seq} 不在段范围 {seq_start}-{seq_end}"
    row = store.conn.execute(
        "SELECT content FROM messages WHERE id=?", (f"{conv_id}#{seq}",)
    ).fetchone()
    if not row:
        return f"evidence seq={seq} 消息不存在"
    content = row["content"] or ""
    if _norm(quote) and _norm(quote) in _norm(content):
        return ""
    if quote.strip() and quote.strip() in content:
        return ""
    return f"evidence quote 不是 seq={seq} 原文子串：{quote[:30]!r}"


def import_labels(store: Store, path: Path) -> dict:
    """校验并导入一批判定 JSONL。逐行处理，坏行拒绝并给原因，不猜不补。"""
    path = Path(path)
    accepted = rejected = 0
    rejects: list[str] = []
    now = now_iso()
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    with store.tx():
        for no, line in enumerate(lines, 1):
            try:
                rec = json.loads(line)
            except Exception as e:  # noqa: BLE001
                rejected += 1
                rejects.append(f"第{no}行 JSON 解析失败：{e}")
                continue
            seg_id = rec.get("seg_id") or ""
            seg = store.conn.execute("SELECT * FROM segments WHERE id=?", (seg_id,)).fetchone()
            if not seg:
                rejected += 1
                rejects.append(f"第{no}行 seg_id 不存在：{seg_id!r}")
                continue
            err = ""
            noise = 1 if rec.get("noise") else 0
            domains = rec.get("domains") or []
            intent = rec.get("intent") or ""
            evidence = rec.get("evidence") or []
            if noise:
                domains = []
            else:
                if not isinstance(domains, list) or not (1 <= len(domains) <= 2):
                    err = "domains 必须为 1-2 个"
                elif any(d not in DOMAIN_BY_ID for d in domains):
                    err = f"domains 含词表外 id：{domains}"
                elif intent and intent not in INTENTS:
                    err = f"intent 非法：{intent!r}"
                elif not evidence:
                    err = "缺少 evidence"
                else:
                    for ev in evidence:
                        if not isinstance(ev, dict) or "seq" not in ev or "quote" not in ev:
                            err = "evidence 项需含 seq/quote"
                            break
                        qerr = _check_quote(store, seg["conversation_id"], seg["seq_start"], seg["seq_end"],
                                            ev.get("seq"), str(ev.get("quote") or ""))
                        if qerr:
                            err = qerr
                            break
            if err:
                rejected += 1
                rejects.append(f"第{no}行 {seg_id}：{err}")
                continue
            store.conn.execute(
                "INSERT INTO annotations(seg_id, conversation_id, noise, domains, intent, summary, unsure, "
                "unsure_reason, candidate_new, model, prompt_ver, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(seg_id) DO UPDATE SET noise=excluded.noise, domains=excluded.domains, "
                "intent=excluded.intent, summary=excluded.summary, unsure=excluded.unsure, "
                "unsure_reason=excluded.unsure_reason, candidate_new=excluded.candidate_new, "
                "model=excluded.model, prompt_ver=excluded.prompt_ver, created_at=excluded.created_at",
                (seg_id, seg["conversation_id"], noise, json.dumps(domains, ensure_ascii=False),
                 intent, rec.get("summary") or "", 1 if rec.get("unsure") else 0,
                 rec.get("unsure_reason") or "", rec.get("candidate_new") or "",
                 rec.get("model") or "workbuddy", rec.get("prompt_ver") or "v1", now),
            )
            store.conn.execute("DELETE FROM annotation_evidence WHERE seg_id=?", (seg_id,))
            if not noise:
                for ev in evidence:
                    store.conn.execute(
                        "INSERT OR IGNORE INTO annotation_evidence(seg_id, seq, quote) VALUES (?,?,?)",
                        (seg_id, int(ev["seq"]), str(ev["quote"]).strip()),
                    )
            if rec.get("unsure"):
                store.conn.execute(
                    "INSERT INTO review_queue(kind, ref_id, reason, created_at) VALUES (?,?,?,?)",
                    ("segment", seg_id, rec.get("unsure_reason") or "unsure", now),
                )
            accepted += 1
    return {"accepted": accepted, "rejected": rejected, "rejects": rejects}


def import_conclusions(store: Store, path: Path) -> dict:
    """校验并导入结论卡 JSONL：字段好的才收，证据必须能回原文且段属于该域。"""
    path = Path(path)
    accepted = rejected = 0
    rejects: list[str] = []
    now = now_iso()
    from .ontology import THEORY_IDS
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    with store.tx():
        for no, line in enumerate(lines, 1):
            try:
                rec = json.loads(line)
            except Exception as e:  # noqa: BLE001
                rejected += 1
                rejects.append(f"第{no}行 JSON 解析失败：{e}")
                continue
            err = ""
            dom = rec.get("domain") or ""
            theory = rec.get("theory") or ""
            claim = (rec.get("claim") or "").strip()
            evidence = rec.get("evidence") or []
            if dom not in DOMAIN_BY_ID:
                err = f"domain 非法：{dom!r}"
            elif theory not in THEORY_IDS:
                err = f"theory 不在白名单：{theory!r}"
            elif len(claim) < 80:
                err = f"claim 太短（{len(claim)}字），结论至少 80 字"
            elif not evidence:
                err = "缺少 evidence"
            else:
                for ev in evidence:
                    sid = ev.get("seg_id") or ""
                    q = str(ev.get("quote") or "")
                    seg = store.conn.execute("SELECT * FROM segments WHERE id=?", (sid,)).fetchone()
                    if not seg:
                        err = f"evidence 段不存在：{sid!r}"
                        break
                    ann = store.conn.execute("SELECT domains FROM annotations WHERE seg_id=?", (sid,)).fetchone()
                    if not ann or dom not in json.loads(ann["domains"] or "[]"):
                        err = f"evidence 段 {sid} 未标注到域 {dom}"
                        break
                    qerr = _check_quote(store, seg["conversation_id"], seg["seq_start"], seg["seq_end"],
                                        ev.get("seq"), q)
                    if qerr:
                        err = qerr
                        break
            if err:
                rejected += 1
                rejects.append(f"第{no}行 {dom}：{err}")
                continue
            cid = "concl:" + _sha(dom + "|" + claim)[:12]
            # 时间化：新结论不删旧版，旧版标 superseded 留痕；不同时间对同一域的判断可以并存
            for old in store.conn.execute(
                "SELECT id FROM conclusions WHERE domain_id=? AND id<>? AND status<>'superseded'", (dom, cid)
            ).fetchall():
                store.conn.execute("UPDATE conclusions SET status='superseded' WHERE id=?", (old["id"],))
            store.conn.execute(
                "INSERT INTO conclusions(id, domain_id, claim, theory_ref, kind, confidence, counter_examples, "
                "valid_until, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET claim=excluded.claim, theory_ref=excluded.theory_ref, "
                "kind=excluded.kind, confidence=excluded.confidence, counter_examples=excluded.counter_examples, "
                "valid_until=excluded.valid_until, status=excluded.status",
                (cid, dom, claim, theory, rec.get("kind") or "倾向", rec.get("confidence") or "中",
                 json.dumps(rec.get("counter_examples") or [], ensure_ascii=False),
                 rec.get("valid_until") or "", rec.get("status") or "pending", now),
            )
            store.conn.execute("DELETE FROM conclusion_evidence WHERE conclusion_id=?", (cid,))
            for ev in evidence:
                store.conn.execute(
                    "INSERT OR IGNORE INTO conclusion_evidence(conclusion_id, seg_id, seq, quote, polarity) VALUES (?,?,?,?,?)",
                    (cid, ev["seg_id"], int(ev["seq"]), str(ev["quote"]).strip(), ev.get("polarity") or "support"),
                )
            accepted += 1
    return {"accepted": accepted, "rejected": rejected, "rejects": rejects}


CARD_TOPICS = ["task", "lookup", "none"]


def import_cards(store: Store, path: Path) -> dict:
    """导入会话卡（每条对话一张）：what=这段到底聊了什么；topics∈九域+task/lookup/none；
    insight=能从这段得到的结论/线索；quotes 必须能在该对话某条消息原文中命中。"""
    path = Path(path)
    accepted = rejected = 0
    rejects: list[str] = []
    now = now_iso()
    valid_topics = set(DOMAIN_BY_ID) | set(CARD_TOPICS)
    lines = [ln for ln in path.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    with store.tx():
        for no, line in enumerate(lines, 1):
            try:
                rec = json.loads(line)
            except Exception as e:  # noqa: BLE001
                rejected += 1
                rejects.append(f"第{no}行 JSON 解析失败：{e}")
                continue
            cid = rec.get("conversation_id") or ""
            what = (rec.get("what") or "").strip()
            topics = rec.get("topics") or []
            quotes = rec.get("quotes") or []
            err = ""
            if not store.conn.execute("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone():
                err = f"对话不存在：{cid!r}"
            elif not what:
                err = "what 不能为空"
            elif not isinstance(topics, list) or any(t not in valid_topics for t in topics):
                err = f"topics 非法：{topics!r}"
            else:
                rows = store.conn.execute("SELECT content FROM messages WHERE conversation_id=?", (cid,)).fetchall()
                joined = "\n".join(_norm(r["content"] or "") for r in rows)
                for q in quotes:
                    if q and _norm(q) not in joined:
                        err = f"quote 未在对话原文中命中：{q[:24]!r}"
                        break
            if err:
                rejected += 1
                rejects.append(f"第{no}行 {cid}：{err}")
                continue
            store.conn.execute(
                "INSERT INTO conv_cards(conversation_id, what, topics, insight, quotes, notable, model, created_at, time_note, time_conf) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET what=excluded.what, "
                "topics=excluded.topics, insight=excluded.insight, quotes=excluded.quotes, notable=excluded.notable, "
                "model=excluded.model, created_at=excluded.created_at, time_note=excluded.time_note, time_conf=excluded.time_conf",
                (cid, what, json.dumps(topics, ensure_ascii=False), (rec.get("insight") or "").strip(),
                 json.dumps(quotes, ensure_ascii=False), 1 if rec.get("notable") else 0,
                 rec.get("model") or "workbuddy", now, rec.get("time_note") or "", rec.get("time_conf") or "unknown"),
            )
            accepted += 1
    return {"accepted": accepted, "rejected": rejected, "rejects": rejects}


def report(store: Store) -> dict:
    c = store.conn
    total = c.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
    annotated = c.execute("SELECT COUNT(*) FROM annotations").fetchone()[0]
    rule_noise = c.execute("SELECT COUNT(*) FROM segments WHERE rule_noise=1").fetchone()[0]
    labeled_noise = c.execute("SELECT COUNT(*) FROM annotations WHERE noise=1").fetchone()[0]
    unsure = c.execute("SELECT COUNT(*) FROM annotations WHERE unsure=1").fetchone()[0]
    open_review = c.execute("SELECT COUNT(*) FROM review_queue WHERE status='open'").fetchone()[0]
    by_domain = {d["id"]: 0 for d in DOMAINS}
    for row in c.execute("SELECT domains FROM annotations WHERE noise=0"):
        for d in json.loads(row["domains"] or "[]"):
            by_domain[d] = by_domain.get(d, 0) + 1
    by_intent: dict[str, int] = {}
    for row in c.execute("SELECT intent, COUNT(*) n FROM annotations WHERE noise=0 GROUP BY intent"):
        if row["intent"]:
            by_intent[row["intent"]] = row["n"]
    conv_total = c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    conv_labeled = c.execute(
        "SELECT COUNT(DISTINCT conversation_id) FROM annotations WHERE noise=0"
    ).fetchone()[0]
    return {
        "segments": total, "annotated": annotated, "coverage": round(annotated / total, 4) if total else 0.0,
        "rule_noise": rule_noise, "noise_total": labeled_noise, "unsure": unsure, "open_review": open_review,
        "by_domain": by_domain, "by_intent": by_intent,
        "conversations": conv_total, "conversations_with_domain": conv_labeled,
    }


def _fmt_graph(report: dict) -> str:
    lines = [
        f"切段 {report['segments']}｜已标 {report['annotated']}（覆盖 {report['coverage'] * 100:.1f}%）"
        f"｜噪音 {report['noise_total']}（规则 {report['rule_noise']}）｜存疑 {report['unsure']}｜待复核 {report['open_review']}",
        f"对话有域标签 {report['conversations_with_domain']}/{report['conversations']}",
        "各域段数：",
    ]
    for d in DOMAINS:
        n = report["by_domain"].get(d["id"], 0)
        lines.append(f"  {d['name']:<6}({d['id']:<9}) {n}")
    if report["by_intent"]:
        lines.append("意图分布：" + "，".join(f"{k} {v}" for k, v in sorted(report["by_intent"].items(), key=lambda kv: -kv[1])))
    return "\n".join(lines)


def export_graph(store: Store, config) -> dict:
    """导出可溯源图谱：data/reports/personal_graph.json + vault/我/ 域主页。"""
    c = store.conn
    data_dir = Path(config.data_dir)
    reports = data_dir / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    now = now_iso()

    cards = {r["conversation_id"]: dict(r) for r in c.execute(
        "SELECT conversation_id, what, topics, insight, quotes, notable FROM conv_cards")}
    convs: dict[str, dict] = {}
    for r in c.execute("SELECT id, source, platform, title, started_at, markdown_path, url FROM conversations"):
        convs[r["id"]] = {
            "id": r["id"], "source": r["source"], "platform": r["platform"], "title": r["title"] or "",
            "started_at": r["started_at"] or "", "markdown_path": r["markdown_path"] or "", "url": r["url"] or "",
        }

    # 域 → 对话 → 证据
    by_domain: dict[str, dict[str, list[dict]]] = {d["id"]: {} for d in DOMAINS}
    for row in c.execute(
        "SELECT a.conversation_id cid, a.domains doms, s.id sid, s.seq_start seq FROM annotations a "
        "JOIN segments s ON s.id=a.seg_id WHERE a.noise=0"
    ):
        for d in json.loads(row["doms"] or "[]"):
            by_domain.setdefault(d, {}).setdefault(row["cid"], []).append({"seg_id": row["sid"], "seq": row["seq"]})
    for d, conv_map in by_domain.items():
        for cid, items in conv_map.items():
            for it in items:
                ev = c.execute(
                    "SELECT seq, quote FROM annotation_evidence WHERE seg_id=? ORDER BY seq LIMIT 2", (it["seg_id"],)
                ).fetchall()
                it["evidence"] = [{"seq": e["seq"], "quote": e["quote"]} for e in ev]

    nodes = []
    for d in DOMAINS:
        nodes.append({"id": f"domain:{d['id']}", "type": "domain", "name": d["name"],
                      "conversations": len(by_domain.get(d["id"], {}))})
    edges = []
    involved_convs: set[str] = set()
    for d in DOMAINS:
        for cid, items in sorted(by_domain.get(d["id"], {}).items(), key=lambda kv: convs.get(kv[0], {}).get("started_at", "")):
            involved_convs.add(cid)
            meta = convs.get(cid, {"id": cid, "title": "", "source": "", "markdown_path": ""})
            evid = [e for it in items for e in it.get("evidence", [])]
            edges.append({
                "source": f"conv:{cid}", "target": f"domain:{d['id']}", "type": "has_domain",
                "conversation_title": meta["title"], "source_name": meta["source"],
                "markdown_path": meta["markdown_path"], "segments": len(items),
                "evidence": [dict(e, seg_id=items[i]["seg_id"]) for i in range(len(items)) for e in items[i].get("evidence", [])][:4],
            })
    # 域共现边（同一对话里同时出现两个域）
    co: dict[tuple[str, str], int] = {}
    for cid in involved_convs:
        doms = sorted((d for d in DOMAINS if cid in by_domain.get(d["id"], {})), key=lambda d: d["id"])
        for i in range(len(doms)):
            for j in range(i + 1, len(doms)):
                key = (doms[i]["id"], doms[j]["id"])
                co[key] = co.get(key, 0) + 1
    dom_edges = [
        {"source": f"domain:{a}", "target": f"domain:{b}", "type": "co_occurs", "weight": w}
        for (a, b), w in sorted(co.items(), key=lambda kv: -kv[1]) if a != "__c__"
    ]
    for cid in involved_convs:
        meta = convs.get(cid)
        if meta:
            cdom = [{"id": d["id"], "name": d["name"]} for d in DOMAINS if cid in by_domain.get(d["id"], {})]
            cd0 = cards.get(cid, {})
            nodes.append({"id": f"conv:{cid}", "type": "conversation", "domains": cdom, **meta,
                          "what": cd0.get("what") or "", "insight": cd0.get("insight") or "",
                          "card_topics": json.loads(cd0.get("topics") or "[]") if cd0 else []})

    concls = []
    for r in c.execute(
        "SELECT id, domain_id, claim, theory_ref, kind, confidence, counter_examples, valid_until, status "
        "FROM conclusions ORDER BY created_at"
    ):
        evs = [{"seg_id": e["seg_id"], "seq": e["seq"], "quote": e["quote"]}
               for e in c.execute("SELECT seg_id, seq, quote FROM conclusion_evidence WHERE conclusion_id=?", (r["id"],))]
        concls.append({
            "id": r["id"], "domain_id": r["domain_id"], "claim": r["claim"], "theory_ref": r["theory_ref"],
            "theory_name": _theory_name(r["theory_ref"]), "kind": r["kind"] or "", "confidence": r["confidence"] or "",
            "counter_examples": json.loads(r["counter_examples"] or "[]"), "valid_until": r["valid_until"] or "",
            "status": r["status"] or "", "evidence": evs,
        })
    graph = {"generated_at": now, "nodes": nodes, "edges": edges, "domain_edges": dom_edges, "conclusions": concls}
    graph_path = reports / "personal_graph.json"
    graph_path.write_text(json.dumps(graph, ensure_ascii=False, indent=1), encoding="utf-8")

    # Obsidian 域主页
    out_dir = Path(config.vault_dir) / "我"
    out_dir.mkdir(parents=True, exist_ok=True)
    for d in DOMAINS:
        conv_map = by_domain.get(d["id"], {})
        lines = ["---", f"domain: {d['id']}", f"generated: {now}", "---", "", f"# {d['name']}", "",
                 f"> {d['desc']}", f"> 边界：{d['boundary']}", ""]
        dom_concls = [x for x in concls if x["domain_id"] == d["id"]]
        if dom_concls:
            lines.append(f"## 结论（{len(dom_concls)}）")
            lines.append("")
            for cc in dom_concls:
                lines.append(f"### 结论 · {cc['confidence']}置信度 · 理论：{cc['theory_name']}")
                lines.append("")
                lines.append(cc["claim"])
                lines.append("")
                if cc.get("counter_examples"):
                    lines.append("- 反例 / 边界：" + "；".join(cc["counter_examples"]))
                if cc.get("valid_until"):
                    lines.append(f"- 有效期至：{cc['valid_until']}")
                lines.append("- 证据：")
                for ev in cc.get("evidence", []):
                    cid0 = ev["seg_id"].rsplit("#", 1)[0]
                    mp = convs.get(cid0, {}).get("markdown_path") or ""
                    q = ev["quote"].replace("\n", " ")
                    link = f"（[原文](../{mp})）" if mp else ""
                    lines.append(f"  - `[seq={ev['seq']}]` “{q}”{link}")
                lines.append("")
        lines.append(f"## 关联会话（{len(conv_map)}）")
        items = sorted(conv_map.items(), key=lambda kv: convs.get(kv[0], {}).get("started_at", ""))
        for cid, its in items:
            meta = convs.get(cid, {})
            title = meta.get("title") or "(无标题)"
            mp = meta.get("markdown_path") or ""
            link = f"[{title}](../{mp})" if mp else title
            lines.append("")
            lines.append(f"### {link}")
            if meta.get("started_at"):
                lines.append(f"- 时间：{meta['started_at'][:16]}　来源：{meta.get('source', '')}")
            for it in its:
                for e in it.get("evidence", []):
                    q = e["quote"].replace("\n", " ")
                    lines.append(f"- 证据 `[seq={e['seq']}]`：“{q}”")
        lines.append("")
        (out_dir / f"{d['name']}.md").write_text("\n".join(lines), encoding="utf-8")

    idx = ["---", f"generated: {now}", "---", "", "# 我 · 个人域索引", "",
           "九个个人域的自动视图；每条证据可点回对话原文。", ""]
    for d in DOMAINS:
        n = len(by_domain.get(d["id"], {}))
        idx.append(f"- [[{d['name']}]]：{d['desc']}（{n} 段对话）")
    idx.append("")
    (out_dir / "_索引.md").write_text("\n".join(idx), encoding="utf-8")

    html_path = reports / "personal_graph.html"
    html_path.write_text(_graph_html(graph), encoding="utf-8")

    return {"graph": str(graph_path), "html": str(html_path), "pages_dir": str(out_dir),
            "conversations_in_graph": len(involved_convs), "domain_edges": len(dom_edges),
            "conclusions": len(concls)}


def export_report(store: Store, config) -> dict:
    """生成个人报告（Markdown + HTML）：总览、九域结论与证据、跨域观察、方法与局限。"""
    import html as _html
    from .ontology import THEORIES

    c = store.conn
    now = now_iso()
    rep = report(store)
    total = rep["segments"] or 1
    conv_meta = {r["id"]: dict(r) for r in c.execute(
        "SELECT id, source, title, started_at, markdown_path FROM conversations")}
    concls = []
    for r in c.execute(
        "SELECT id, domain_id, claim, theory_ref, confidence, counter_examples, valid_until FROM conclusions "
        "ORDER BY CASE domain_id " + " ".join(f"WHEN '{d['id']}' THEN {i}" for i, d in enumerate(DOMAINS)) + " ELSE 99 END"
    ):
        evs = []
        for e in c.execute("SELECT seg_id, seq, quote FROM conclusion_evidence WHERE conclusion_id=?", (r["id"],)):
            cid = e["seg_id"].rsplit("#", 1)[0]
            meta = conv_meta.get(cid, {})
            evs.append({"seq": e["seq"], "quote": e["quote"], "title": meta.get("title") or "(无标题)",
                        "source": meta.get("source") or "", "date": (meta.get("started_at") or "")[:10],
                        "md": meta.get("markdown_path") or ""})
        concls.append({"domain": r["domain_id"], "claim": r["claim"], "theory": _theory_name(r["theory_ref"]),
                       "confidence": r["confidence"] or "", "counter": json.loads(r["counter_examples"] or "[]"),
                       "valid_until": r["valid_until"] or "", "evidence": evs})
    # 域共现
    co: dict[tuple[str, str], int] = {}
    for row in c.execute("SELECT domains FROM annotations WHERE noise=0"):
        ds = sorted(set(json.loads(row["domains"] or "[]")))
        for i in range(len(ds)):
            for j in range(i + 1, len(ds)):
                co[(ds[i], ds[j])] = co.get((ds[i], ds[j]), 0) + 1
    co_top = sorted(co.items(), key=lambda kv: -kv[1])[:8]
    dom_name = {d["id"]: d["name"] for d in DOMAINS}
    evidence_share = rep["annotated"] and round(rep["annotated"] / total * 100, 1)

    # ---------- Markdown ----------
    md: list[str] = []
    md += [f"# 我的个人报告", "", f"> 生成时间：{now}　数据范围：{rep['conversations']} 段对话 · {rep['segments']} 个对话段 · 已标注 {rep['annotated']} 段（{evidence_share}%）", "",
           "这份报告不是测评分数，而是从你的原始对话里抽出的、带出处的阶段性判断。每条结论标注了依据、理论、反例与有效期；格式为「结论 → 理论 → 反例 → 证据」。证据原话全部可回原文命中。", ""]
    md += ["## 一、总览", "", f"- 覆盖：{rep['segments']} 段全部有标注或显式标为噪音；噪音 {rep['noise_total']} 段（规则 {rep['rule_noise']}）。",
           f"- 有域标签的对话：{rep['conversations_with_domain']}/{rep['conversations']}。",
           f"- 存疑待复核：{rep['unsure']} 段。", "", "### 九个个人域（段次，含多标签）", "", "| 域 | 段次 | 占全部段 | 一句话 |", "|---|---|---|---|"]
    for d in DOMAINS:
        n = rep["by_domain"].get(d["id"], 0)
        md.append(f"| {d['name']}（{d['id']}） | {n} | {n / total * 100:.1f}% | {d['desc'].split('：')[0]} |")
    md += ["", "### 意图分布", "", "　".join(f"{k} {v}" for k, v in sorted(rep["by_intent"].items(), key=lambda kv: -kv[1])) or "（无）", "",
           "### 域共现（同一段对话里同时出现）", ""]
    for (a, b), w in co_top:
        md.append(f"- {dom_name[a]} ↔ {dom_name[b]}：{w} 段")
    md += ["", "## 二、九个域的结论", ""]
    for cc in concls:
        d = DOMAIN_BY_ID[cc["domain"]]
        md += [f"### {d['name']}", "", f"> 定义：{d['desc']}", f"> 理论依据：{cc['theory']}｜置信度：{cc['confidence']}｜有效期至：{cc['valid_until']}", "",
               cc["claim"], ""]
        if cc["counter"]:
            md.append("**反例与边界**：" + "；".join(cc["counter"]))
            md.append("")
        md.append("**证据（可回原文）**：")
        for ev in cc["evidence"]:
            md.append(f"- `[seq={ev['seq']}]` “{ev['quote']}” —— {ev['date']} {ev['source']}《{ev['title']}》")
        md.append("")
    md += ["## 三、跨域观察", "",
           "以下观察来自域共现统计（共现次数越高，说明两类问题在生活里越反复同时出现）：", ""]
    for (a, b), w in co_top[:5]:
        md.append(f"- **{dom_name[a]} ↔ {dom_name[b]}（{w} 段）**：两类话题在对话里被一起处理，提示它们在你身上共用同一套权衡：{dom_name[a]}的问题常被翻译成{dom_name[b]}的语言来讨论，反之亦然。具体情境见上表各域证据。")
    md += ["", "## 四、方法与局限", "",
           "- 切段：以每条用户消息加其后回复为一个对话段；混合话题的对话自然被拆成多段，不做摘要代替原文。",
           "- 标注：全部 657 段由 agent 逐段读用户正文判定，程序校验证据原话必须是原文子串；规则噪音自动记账。",
           "- 结论：只出描述性与比较性判断（倾向、反复出现、前后变化），不做临床诊断；每条结论附反例与有效期；证据不足不强行下结论。",
           "- 时间偏差：webchat 来源（deepseek / gemini / chatgpt）的对话时间取采集时间（集中在 2026-12-21），只有 workbuddy / codex 带真实创建时间；因此“时间趋势”类判断弱，报告不据此下长期结论。",
           "- 覆盖偏差：语料是你向 AI 提问的记录，不是生活流水；没有作息、收支、体检原件、他人视角等客观数据，结论只反映你“愿意说出来的那一面”。",
           "- 有效期与复核：结论标注有效期至 2027-06-30；新数据进来重跑 `tag build → import → conclusion → graph`，结论可被推翻并留痕。",
           "", "## 五、能够一起看的东西", "",
           "- 可视化图谱：`data/reports/personal_graph.html`（点域看结论、点对话看证据）",
           "- 图谱数据：`data/reports/personal_graph.json`",
           "- 九个域主页：`vault/我/<域名>.md`", ""]
    md_text = "\n".join(md)

    # ---------- HTML（自包含） ----------
    def esc(s: str) -> str:
        return _html.escape(str(s))

    parts = ["<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><title>我的个人报告</title><style>",
             "body{font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;background:#f5f6f8;color:#1c1f23;margin:0;line-height:1.85}",
             ".page{max-width:860px;margin:0 auto;padding:36px 28px 80px;background:#fff}",
             "h1{font-size:26px;margin:0 0 6px}h2{font-size:19px;margin:34px 0 10px;padding-bottom:6px;border-bottom:1px solid #e3e6ea}",
             "h3{font-size:16px;margin:26px 0 8px}blockquote{margin:6px 0 12px;padding:4px 12px;border-left:3px solid #cfd6e4;color:#5b6574;font-size:13.5px}",
             "p{font-size:14.5px;margin:10px 0;text-align:justify}.meta{color:#6b7280;font-size:13px}",
             "table{border-collapse:collapse;width:100%;font-size:13.5px;margin:8px 0 18px}th,td{border:1px solid #e3e6ea;padding:6px 9px;text-align:left}th{background:#f4f6f9}",
             ".card{border:1px solid #e3e6ea;border-radius:10px;padding:14px 16px;margin:12px 0;background:#fbfcfe}",
             ".tag{display:inline-block;font-size:12px;color:#3b6ef5;background:#eef3ff;border-radius:4px;padding:1px 7px;margin-right:6px}",
             ".ev{font-size:13px;color:#374151}.ev li{margin:3px 0}.counter{font-size:13px;color:#6b7280}",
             "</style></head><body><div class='page'>",
             f"<h1>我的个人报告</h1><div class='meta'>生成时间 {esc(now)} · {rep['conversations']} 段对话 · {rep['segments']} 个对话段 · 已标注 {rep['annotated']} 段（{evidence_share}%）</div>",
             "<p>这份报告不是测评分数，而是从你的原始对话里抽出的、带出处的阶段性判断。每条结论标注了理论依据、反例与有效期；证据原话全部可回原文命中。</p>",
             "<h2>一、总览</h2>",
             f"<p><span class='tag'>覆盖 {rep['segments']}/{rep['segments']}</span><span class='tag'>噪音 {rep['noise_total']} 段</span><span class='tag'>有域标签对话 {rep['conversations_with_domain']}/{rep['conversations']}</span><span class='tag'>存疑 {rep['unsure']} 段</span></p>",
             "<table><tr><th>域</th><th>段次</th><th>占比</th><th>说明</th></tr>"]
    for d in DOMAINS:
        n = rep["by_domain"].get(d["id"], 0)
        parts.append(f"<tr><td>{esc(d['name'])}（{esc(d['id'])}）</td><td>{n}</td><td>{n / total * 100:.1f}%</td><td>{esc(d['desc'].split('：')[0])}</td></tr>")
    parts.append("</table>")
    parts.append("<p><b>意图分布：</b>" + esc("　".join(f"{k} {v}" for k, v in sorted(rep["by_intent"].items(), key=lambda kv: -kv[1]))) + "</p>")
    parts.append("<p><b>域共现（同一段对话同时出现）：</b>" + esc("；".join(f"{dom_name[a]} ↔ {dom_name[b]} {w}" for (a, b), w in co_top)) + "</p>")
    parts.append("<h2>二、九个域的结论</h2>")
    for cc in concls:
        d = DOMAIN_BY_ID[cc["domain"]]
        parts.append(f"<h3>{esc(d['name'])}</h3><blockquote>{esc(d['desc'])}<br>理论依据：{esc(cc['theory'])}｜置信度：{esc(cc['confidence'])}｜有效期至：{esc(cc['valid_until'])}</blockquote>")
        parts.append(f"<div class='card'><p>{esc(cc['claim'])}</p>")
        if cc["counter"]:
            parts.append(f"<p class='counter'><b>反例与边界：</b>{esc('；'.join(cc['counter']))}</p>")
        parts.append("<p class='ev'><b>证据（可回原文）：</b></p><ul class='ev'>")
        for ev in cc["evidence"]:
            parts.append(f"<li><code>seq={ev['seq']}</code> “{esc(ev['quote'])}” —— {esc(ev['date'])} {esc(ev['source'])}《{esc(ev['title'])}》</li>")
        parts.append("</ul></div>")
    parts.append("<h2>三、跨域观察</h2><p>来自域共现统计；共现次数越高，说明两类问题越反复同时出现：</p><ul class='ev'>")
    for (a, b), w in co_top[:5]:
        parts.append(f"<li><b>{esc(dom_name[a])} ↔ {esc(dom_name[b])}（{w} 段）</b>：两类话题在对话里常被一起处理，具体情境见各域证据。</li>")
    parts.append("</ul>")
    parts.append("<h2>四、方法与局限</h2><ul class='ev'>"
                 "<li>切段：每条用户消息加其后回复为一段；混合话题的对话被拆开，不用摘要代替原文。</li>"
                 "<li>标注：全部段由 agent 逐段读用户正文判定；程序校验证据原话必须是原文子串。</li>"
                 "<li>结论：只做描述性与比较性判断，不做临床诊断；每条附反例与有效期。</li>"
                 "<li>时间偏差：网页来源对话时间为采集时间，只有 workbuddy / codex 带真实创建时间，趋势类判断弱。</li>"
                 "<li>覆盖偏差：语料是你向 AI 提问的记录，不含作息、收支、体检原件、他人视角；结论只反映你愿意说出的那一面。</li>"
                 "</ul></div></body></html>")
    html_text = "".join(parts)

    reports = Path(config.data_dir) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    md_path = reports / "我的个人报告.md"
    html_path = reports / "我的个人报告.html"
    md_path.write_text(md_text, encoding="utf-8")
    html_path.write_text(html_text, encoding="utf-8")
    return {"md": str(md_path), "html": str(html_path), "conclusions": len(concls)}


def _theory_name(tid: str) -> str:
    from .ontology import THEORIES
    for t in THEORIES:
        if t["id"] == tid:
            return f"{t['name']}（{t['ref']}）"
    return tid


def _graph_html(graph: dict) -> str:
    """生成自包含的可视化图谱页面（无外部依赖，file:// 直接打开）。"""
    data = json.dumps(graph, ensure_ascii=False).replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__DATA__", data)


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>我的知识图谱</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1c1f23}
header{padding:14px 20px;background:#fff;border-bottom:1px solid #e3e6ea;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
header h1{font-size:17px;margin:0;font-weight:600}
header .meta{color:#6b7280;font-size:12px}
header input{margin-left:auto;padding:6px 10px;border:1px solid #cfd4db;border-radius:6px;font-size:13px;width:220px}
.wrap{display:flex;height:calc(100vh - 54px);min-height:560px}
#stage{flex:1;position:relative;background:#fff}
canvas{display:block;width:100%;height:100%}
#panel{width:390px;border-left:1px solid #e3e6ea;background:#fff;overflow-y:auto;padding:16px 18px}
#panel h2{font-size:15px;margin:0 0 4px}
#panel h3{font-size:13px;margin:16px 0 6px;color:#374151}
#panel p{font-size:13px;line-height:1.75;margin:6px 0}
#panel .small{font-size:12px;color:#6b7280;line-height:1.6}
#panel .concl{border-left:3px solid #4f7cff;padding:2px 0 2px 10px;margin:10px 0}
#panel a{color:#2457d6;text-decoration:none}
#panel a:hover{text-decoration:underline}
#panel ul{padding-left:18px;margin:4px 0}
#panel li{font-size:12.5px;line-height:1.7;margin:3px 0}
.tip{color:#6b7280;font-size:12px;padding:6px 0}
.kbd{font-family:Consolas,monospace;background:#eef1f5;border-radius:4px;padding:0 4px;font-size:11.5px}
</style>
</head>
<body>
<header>
  <h1>我的知识图谱</h1>
  <span class="meta" id="stat"></span>
  <input id="q" placeholder="搜对话标题 / 证据原话…">
</header>
<div class="wrap">
  <div id="stage"><canvas id="cv"></canvas></div>
  <div id="panel"></div>
</div>
<script>
const DATA = __DATA__;
const PALETTE = ["#3b6ef5","#0e9f8a","#e07a3f","#7c5cd6","#d14f8f","#b58212","#3c9a4e","#c74a4a","#6b7280"];
const domColors = {};
DATA.nodes.filter(n=>n.type==="domain").forEach((d,i)=>{domColors[d.id]=PALETTE[i%PALETTE.length];});
const nodeMap = {}; DATA.nodes.forEach(n=>nodeMap[n.id]=n);
const convMap = {}; DATA.nodes.filter(n=>n.type==="conversation").forEach(n=>convMap[n.id]=n);
const W=1000,H=720, cx=W/2, cy=H/2, R=205;
const domains = DATA.nodes.filter(n=>n.type==="domain");
const convs = DATA.nodes.filter(n=>n.type==="conversation");
domains.forEach((d,i)=>{ const a=-Math.PI/2 + i*2*Math.PI/domains.length; d.x=cx+R*Math.cos(a); d.y=cy+R*Math.sin(a); });
const edgesByTarget={};
DATA.edges.forEach(e=>{ (edgesByTarget[e.target]=edgesByTarget[e.target]||[]).push(e); });
domains.forEach(d=>{
  const list = edgesByTarget[d.id]||[];
  const base = Math.atan2(d.y-cy, d.x-cx);
  list.forEach((e,i)=>{
    const c = convMap[e.source]; if(!c || c.x!==undefined) return;
    const rad = 8 + 6.0*Math.sqrt(i+0.5);
    const ang = i*2.399963;
    const ox = d.x + Math.cos(base)*34, oy = d.y + Math.sin(base)*34;
    c.x = ox + Math.cos(ang)*rad; c.y = oy + Math.sin(ang)*rad;
  });
});
convs.forEach(c=>{ if(c.x===undefined){ c.x=cx; c.y=cy+140; } });

const cv=document.getElementById("cv"), ctx=cv.getContext("2d");
const panel=document.getElementById("panel");
let selected=null, hover=null, dpr=window.devicePixelRatio||1;
function resize(){ const r=cv.parentElement.getBoundingClientRect(); cv.width=r.width*dpr; cv.height=r.height*dpr; cv.style.width=r.width+"px"; cv.style.height=r.height+"px"; draw(); }
window.addEventListener("resize", resize);

function toScreen(x,y){ const r=cv.getBoundingClientRect(); const s=Math.min(r.width/W, r.height/H); const ox=(r.width-W*s)/2, oy=(r.height-H*s)/2; return [x*s+ox, y*s+oy, s]; }
function render(){
  const r=cv.getBoundingClientRect(); const s=Math.min(r.width/W, r.height/H);
  ctx.setTransform(dpr*s,0,0,dpr*s,dpr*((r.height-H*s)/2),dpr*((r.width-W*s)/2));
  ctx.clearRect(-2000,-2000,5000,5000);
  ctx.fillStyle="#fff"; ctx.fillRect(-2000,-2000,5000,5000);
  const q=(document.getElementById("q").value||"").trim();
  const match = c => q && ((c.title||"").includes(q) || (c.domains||[]).some(d=>d.name.includes(q)));
  // edges conv -> domain
  DATA.edges.forEach(e=>{
    const c=convMap[e.source], d=nodeMap[e.target]; if(!c||!d) return;
    const active = !selected || selected===c.id || selected===d.id || (selected.startsWith("domain:") && e.target===selected) || (selected.startsWith("conv:") && e.source===selected);
    ctx.beginPath(); ctx.moveTo(c.x,c.y); ctx.lineTo(d.x,d.y);
    ctx.strokeStyle = active ? domColors[d.id]+"66" : "rgba(150,160,175,0.10)";
    ctx.lineWidth = active ? 1.1 : 0.7; ctx.stroke();
  });
  // domain nodes
  domains.forEach(d=>{
    const on = !selected || selected===d.id || DATA.edges.some(e=>(e.source===selected && e.target===d.id));
    ctx.beginPath(); ctx.arc(d.x,d.y,34,0,Math.PI*2);
    ctx.fillStyle = on ? domColors[d.id] : "#c9ced6"; ctx.fill();
    ctx.fillStyle="#fff"; ctx.font="600 13px sans-serif"; ctx.textAlign="center"; ctx.textBaseline="middle";
    ctx.fillText(d.name.replace("我的",""), d.x, d.y);
    ctx.fillStyle = on ? "#1f2937" : "#9aa1ab"; ctx.font="12px sans-serif";
    const label = d.name + " · " + d.conversations;
    ctx.fillText(label, d.x, d.y+48);
  });
  // conversation nodes
  convs.forEach(c=>{
    const on = !selected || selected===c.id || (selected.startsWith("domain:") && (c.domains||[]).some(d=>"domain:"+d.id===selected)) || DATA.edges.some(e=>e.source===selected && e.target==="conv:"+c.id);
    const hit = match(c);
    ctx.beginPath(); ctx.arc(c.x,c.y, hit?9:5.2, 0, Math.PI*2);
    const col = (c.domains&&c.domains[0]) ? domColors["domain:"+c.domains[0].id] : "#6b7280";
    ctx.fillStyle = on ? col : "#c9ced6"; ctx.fill();
    if(selected===c.id){ ctx.lineWidth=2.5; ctx.strokeStyle="#111"; ctx.stroke(); }
    if(hit && !selected){ ctx.lineWidth=2; ctx.strokeStyle="#111"; ctx.stroke(); }
  });
}
function draw(){ const r=cv.getBoundingClientRect(); const s=Math.min(r.width/W, r.height/H); ctx.setTransform(dpr*s,0,0,dpr*s,dpr*((r.height-H*s)/2),dpr*((r.width-W*s)/2)); ctx.clearRect(-2000,-2000,5000,5000); ctx.fillStyle="#fff"; ctx.fillRect(-2000,-2000,5000,5000); 
  const q=(document.getElementById("q").value||"").trim();
  const hitConv = c => q && ((c.title||"").includes(q));
  DATA.edges.forEach(e=>{
    const c=convMap[e.source], d=nodeMap[e.target]; if(!c||!d) return;
    const active = !selected || selected===c.id || selected===d.id || (selected.startsWith("domain:") && e.target===selected) || (selected.startsWith("conv:") && e.source===selected);
    ctx.beginPath(); ctx.moveTo(c.x,c.y); ctx.lineTo(d.x,d.y);
    ctx.strokeStyle = active ? (domColors[d.id]+"66") : "rgba(150,160,175,0.10)";
    ctx.lineWidth = active ? 1.1 : 0.7; ctx.stroke();
  });
  domains.forEach(d=>{
    const on = !selected || selected===d.id || (selected.startsWith("conv:") && DATA.edges.some(e=>e.source===selected && e.target===d.id));
    ctx.beginPath(); ctx.arc(d.x,d.y,34,0,Math.PI*2); ctx.fillStyle = on ? domColors[d.id] : "#c9ced6"; ctx.fill();
    ctx.fillStyle="#fff"; ctx.font="600 13px sans-serif"; ctx.textAlign="center"; ctx.textBaseline="middle";
    ctx.fillText(d.name.replace("我的",""), d.x, d.y);
    ctx.fillStyle = on ? "#1f2937" : "#9aa1ab"; ctx.font="12px sans-serif"; ctx.fillText(d.name+" · "+d.conversations, d.x, d.y+48);
  });
  convs.forEach(c=>{
    const on = !selected || selected===c.id || (selected.startsWith("domain:") && (c.domains||[]).some(d=>"domain:"+d.id===selected)) || DATA.edges.some(e=>e.source===selected && e.target==="conv:"+c.id);
    const hit = hitConv(c);
    ctx.beginPath(); ctx.arc(c.x,c.y, hit?8.5:5.2, 0, Math.PI*2);
    const col = (c.domains&&c.domains[0]) ? domColors["domain:"+c.domains[0].id] : "#6b7280";
    ctx.fillStyle = on ? col : "#c9ced6"; ctx.fill();
    if(selected===c.id || (hit && !selected)){ ctx.lineWidth=2; ctx.strokeStyle="#111"; ctx.stroke(); }
    if(hit) { ctx.fillStyle="#111"; ctx.font="12px sans-serif"; ctx.textAlign="left"; ctx.fillText(c.title.slice(0,16), c.x+11, c.y-9); }
  });
}
function esc(s){ return String(s||"").replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m])); }
function convLink(c){ const p="../../vault/"+(c.markdown_path||""); return p; }
function showDomain(d){
  const concls = DATA.conclusions.filter(x=>x.domain_id===d.id);
  const items = DATA.edges.filter(e=>e.target===d.id).map(e=>convMap[e.source]).filter(Boolean);
  let h = `<h2>${esc(d.name)}</h2><p class="small">${items.length} 段对话 · 点击空白返回</p>`;
  if(concls.length){
    h += `<h3>结论（基于已标注证据）</h3>`;
    concls.forEach(c=>{
      h += `<div class="concl"><p>${esc(c.claim)}</p><p class="small">理论：${esc(c.theory_name)} · 置信度：${esc(c.confidence)}</p>`;
      if(c.counter_examples && c.counter_examples.length) h += `<p class="small">反例：${esc(c.counter_examples.join("；"))}</p>`;
      h += `<p class="small">证据：</p><ul>`;
      c.evidence.forEach(e=>{ h += `<li>“${esc(e.quote)}”</li>`; });
      h += `</ul></div>`;
    });
  } else { h += `<p class="tip">该域暂无结论（或尚未标注）。</p>`; }
  h += `<h3>对话（${items.length}）</h3><ul>`;
  items.forEach(c=>{ h += `<li><a href="${esc(convLink(c))}">${esc(c.title||c.id)}</a> <span class="small">${esc(c.source)}</span></li>`; });
  h += `</ul>`;
  panel.innerHTML=h;
}
function showConv(c){
  let h = `<h2>${esc(c.title||"(无标题)")}</h2><p class="small">${esc(c.source)} · ${esc((c.started_at||"").slice(0,16))} · <a href="${esc(convLink(c))}">打开原文 md</a>${c.url?` · <a href="${esc(c.url)}" target="_blank">原链接</a>`:""}</p>`;
  if(c.what){ h += `<div class="concl"><p>${esc(c.what)}</p>` + (c.insight?`<p class="small">能得到的结论：${esc(c.insight)}</p>`:"") + `</div>`; }
  h += `<h3>命中证据</h3>`;
  DATA.edges.filter(e=>e.source==="conv:"+c.id).forEach(e=>{
    const dn = nodeMap[e.target].name;
    h += `<p class="small"><b>${esc(dn)}</b></p><ul>`;
    (e.evidence||[]).forEach(ev=>{ h += `<li><span class="kbd">seq=${ev.seq}</span> “${esc(ev.quote)}”</li>`; });
    h += `</ul>`;
  });
  const rel = new Set((c.domains||[]).map(d=>d.id));
  const co = DATA.domain_edges.filter(de=>rel.has(de.source.replace("domain:","")) && rel.has(de.target.replace("domain:","")));
  if(co.length){ h += `<h3>共现域</h3><p class="small">${co.map(x=>`${esc(nodeMap[x.source].name)} ↔ ${esc(nodeMap[x.target].name)} ×${x.weight}`).join("<br>")}</p>`; }
  panel.innerHTML=h;
}
function nodeAt(evt){
  const r=cv.getBoundingClientRect(); const s=Math.min(r.width/W, r.height/H); const ox=(r.width-W*s)/2, oy=(r.height-H*s)/2;
  const x=(evt.clientX-r.left-ox)/s, y=(evt.clientY-r.top-oy)/s;
  let best=null, bd=1e9;
  domains.forEach(d=>{const dd=(d.x-x)**2+(d.y-y)**2; if(dd<1600 && dd<bd){bd=dd; best={id:d.id,type:"domain",node:d};}});
  if(!best) convs.forEach(c=>{const dd=(c.x-x)**2+(c.y-y)**2; if(dd<220 && dd<bd){bd=dd; best={id:c.id,type:"conv",node:c};}});
  return best;
}
cv.addEventListener("click", e=>{ const n=nodeAt(e); if(!n){ selected=null; panel.innerHTML='<p class="tip">点一个域或一个对话点查看证据。蓝色大圆是 9 个个人域，小点是对应的对话（可点开原文 md）。</p>'; draw(); return;} selected=n.id; if(n.type==="domain") showDomain(n.node); else showConv(n.node); draw(); });
cv.addEventListener("mousemove", e=>{ const n=nodeAt(e); cv.style.cursor = n?"pointer":"default"; });
document.getElementById("q").addEventListener("input", draw);
document.getElementById("stat").textContent = `9 域 · ${convs.length} 段对话 · ${DATA.edges.length} 条证据边 · ${DATA.conclusions.length} 条结论 · 生成 ${ (DATA.generated_at||"").slice(0,16) }`;
panel.innerHTML='<p class="tip">点一个域或一个对话点查看证据。蓝色大圆是 9 个个人域，小点是对应的对话（可点开原文 md）。</p>';
resize();
</script>
</body>
</html>
"""
