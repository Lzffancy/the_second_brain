#!/usr/bin/env python
"""AI 对话断言语义抽检样本（只读 final_v1/ontology.db）。

抽样：40 条 self_stated 随机 + 全部 20 条 implicit_adopted = 60 条。
输出：data/eval/ai_audit_v1.jsonl（可交给 preaudit_assertions.py 做 AI 预审）
      data/eval/ai_audit_v1_manifest.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "ontology" / "final_v1" / "ontology.db"
OUT = ROOT / "data" / "eval" / "ai_audit_v1.jsonl"
MANIFEST = ROOT / "data" / "eval" / "ai_audit_v1_manifest.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=20261223)
    ap.add_argument("--n-main", type=int, default=40)
    args = ap.parse_args()
    con = sqlite3.connect(DB.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute("""
        select a.*, t.title as thread_title, t.date as thread_date, s.name as platform
        from assertions a join threads t on t.thread_id=a.thread_id
        join sessions s on s.session_id=t.session_id
        where t.source_type='ai_chat'
    """).fetchall()
    main_pool = [r for r in rows if r["epistemic"] == "self_stated"]
    implicit = [r for r in rows if r["epistemic"] == "implicit_adopted"]
    rng = random.Random(args.seed)
    picked = rng.sample(main_pool, min(args.n_main, len(main_pool)))
    items = []
    for i, (r, stratum) in enumerate([(x, "ai_main") for x in picked] + [(x, "ai_implicit_adopted") for x in implicit], 1):
        ev_ids = json.loads(r["evidence_ids_json"] or "[]")
        evidence = []
        for eid in ev_ids:
            e = con.execute("select source_ref, speaker, time, quote from evidence where id=?", (eid,)).fetchone()
            if e:
                evidence.append(dict(e))
        refs = []
        if r["epistemic"] == "implicit_adopted":
            refs = [dict(x) for x in con.execute(
                "select title, excerpt, time from reference_passages where thread_id=?", (r["thread_id"],))]
        items.append({
            "assertion_id": r["id"],
            "thread_id": r["thread_id"],
            "source_type": "ai_chat",
            "platform": r["platform"],
            "thread_title": r["thread_title"],
            "date": r["thread_date"],
            "assertion": {
                "assertion_type": r["assertion_type"], "text": r["text"], "speaker": r["speaker"],
                "epistemic": r["epistemic"], "adoption_level": r["adoption_level"],
                "adoption_signals": [], "status": r["status"], "event_time": r["event_time"],
                "valid_from": r["valid_from"], "valid_to": r["valid_to"], "as_of": r["as_of"],
                "stability": r["stability"], "confidence": r["confidence"],
                "topics": json.loads(r["topics_json"] or "[]"),
            },
            "evidence": evidence,
            "reference_passages": refs,
            "has_self_evidence": any(e.get("speaker") == "self" for e in evidence),
            "is_implicit_adopted": r["epistemic"] == "implicit_adopted",
            "stratum": stratum,
            "audit_id": f"ai{i:03d}",
            "audit_version": "ai_v1",
            "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in items) + "\n", encoding="utf-8")
    manifest = {
        "schema": "sb.eval.ai_audit.manifest.v1",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "population_ai_assertions": len(rows),
        "population_main": len(main_pool),
        "population_implicit": len(implicit),
        "sampled_main": len(picked),
        "sampled_implicit": len(implicit),
        "total": len(items),
        "seed": args.seed,
        "note": "AI preaudit sample only; not human verdict. Stratified: ai_main random + all ai_implicit_adopted.",
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
