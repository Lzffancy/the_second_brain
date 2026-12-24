#!/usr/bin/env python
"""跑 golden set 的词法检索基线，并核对第一版本体对期望证据的覆盖。

这是 P0 的「现状基线」：只测 ContextService.search 的检索命中，
不改检索逻辑、不调用 LLM、不把答案生成质量混进来。

用法：
  python pipeline/eval_baseline.py \
      --golden data/eval/golden_v1.jsonl \
      --out data/eval/baseline_v1.json
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brain.context import ContextService  # noqa: E402

DEFAULT_GOLDEN = ROOT / "data" / "eval" / "golden_v1.jsonl"
DEFAULT_OUT = ROOT / "data" / "eval" / "baseline_v1.json"
FINAL_DB = ROOT / "data" / "ontology" / "final_v1" / "ontology.db"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pct(n: int, d: int) -> float | None:
    return round(n / d * 100, 1) if d else None


def _source_family(evidence_id: str) -> str:
    if evidence_id.startswith("wechat:"):
        return "wechat"
    if evidence_id.startswith("brain:"):
        return "brain"
    if evidence_id.startswith("file:") or evidence_id.startswith("note:"):
        return "file/note"
    return "other"


def load_ontology_coverage() -> dict[str, Any]:
    if not FINAL_DB.exists():
        return {"available": False}
    con = sqlite3.connect(FINAL_DB.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        ev = {r[0]: {"thread_ids": [], "evidence_id": r[1], "thread_id": r[2]}
              for r in con.execute("SELECT source_ref, id, thread_id FROM evidence")}
        for source_ref, thread_id in con.execute("SELECT source_ref, thread_id FROM evidence"):
            if source_ref in ev and thread_id not in ev[source_ref]["thread_ids"]:
                ev[source_ref]["thread_ids"].append(thread_id)
        assertion_counts = {
            r[0]: r[1] for r in con.execute(
                "SELECT e.source_ref, COUNT(DISTINCT ae.assertion_id) "
                "FROM evidence e JOIN assertion_evidence ae ON ae.evidence_id=e.id "
                "GROUP BY e.source_ref")
        }
    finally:
        con.close()
    return {"available": True, "evidence": ev, "assertion_counts": assertion_counts}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--limit", type=int, default=20, help="检索候选上限；hit@5/10/20 都从这一次结果切出")
    args = ap.parse_args()
    golden_path = Path(args.golden)
    golden = _read_jsonl(golden_path)
    svc = ContextService()
    ontology = load_ontology_coverage()

    per_item = []
    for item in golden:
        q = item["question"]
        res = svc.search(q, limit=max(20, args.limit))
        hits = res.get("hits") or []
        expected = list(item.get("expected_evidence_ids") or [])
        expected_set = set(expected)
        hit_ids = [h.get("evidence_id") for h in hits]
        rank = next((i + 1 for i, h in enumerate(hit_ids) if h in expected_set), None)
        expected_threads = set(item.get("source_thread_ids") or [])
        first_thread_rank = None
        if ontology.get("available"):
            for i, h in enumerate(hits):
                info = ontology["evidence"].get(h.get("evidence_id"))
                if info and expected_threads & set(info["thread_ids"]):
                    first_thread_rank = i + 1
                    break
        # ontology coverage of expected evidence
        cov = []
        for eid in expected:
            info = ontology.get("evidence", {}).get(eid)
            cov.append({
                "evidence_id": eid,
                "in_final_v1_evidence": bool(info),
                "in_source_thread": bool(info and expected_threads & set(info["thread_ids"])),
                "linked_to_assertions": ontology.get("assertion_counts", {}).get(eid, 0),
            })
        per_item.append({
            "id": item["id"], "category": item.get("category"), "answerable": item.get("answerable", True),
            "question": q,
            "hit_at_5": bool(rank is not None and rank <= 5) if item.get("answerable", True) else None,
            "hit_at_10": bool(rank is not None and rank <= 10) if item.get("answerable", True) else None,
            "hit_at_20": bool(rank is not None and rank <= 20) if item.get("answerable", True) else None,
            "first_expected_rank": rank,
            "thread_hit_at_5": bool(first_thread_rank is not None and first_thread_rank <= 5)
            if item.get("answerable", True) and first_thread_rank is not None else (False if item.get("answerable", True) and ontology.get("available") else None),
            "first_expected_thread_rank": first_thread_rank,
            "expected_source_family": sorted({_source_family(e) for e in expected}),
            "candidate_count": res.get("candidate_count", 0),
            "returned_count": len(hits),
            "terms": res.get("terms") or [],
            "expected_evidence_ids": expected,
            "expected_evidence_coverage": cov,
            "top5": [
                {"rank": i + 1, "evidence_id": h.get("evidence_id"), "source": h.get("source"),
                 "title": h.get("title"), "role": h.get("role"), "date": h.get("date")}
                for i, h in enumerate(hits[:5])
            ],
            "source_thread_ids": item.get("source_thread_ids") or [],
            "expected_answer": item.get("expected_answer"),
        })

    ans = [x for x in per_item if x["answerable"]]
    neg = [x for x in per_item if not x["answerable"]]

    def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        if not n:
            return {"n": 0}
        ranks = [r["first_expected_rank"] for r in rows if r["first_expected_rank"] is not None]
        return {
            "n": n,
            "hit_at_5": sum(1 for r in rows if r["hit_at_5"]) ,
            "hit_at_5_pct": _pct(sum(1 for r in rows if r["hit_at_5"]), n),
            "hit_at_10": sum(1 for r in rows if r["hit_at_10"]),
            "hit_at_10_pct": _pct(sum(1 for r in rows if r["hit_at_10"]), n),
            "hit_at_20": sum(1 for r in rows if r["hit_at_20"]),
            "hit_at_20_pct": _pct(sum(1 for r in rows if r["hit_at_20"]), n),
            "mrr": round(sum(1 / r for r in ranks) / n, 4) if ranks else 0.0,
            "mean_candidate_count": round(sum(r["candidate_count"] for r in rows) / n, 1),
            "thread_hit_at_5": sum(1 for r in rows if r["thread_hit_at_5"]),
            "thread_hit_at_5_pct": _pct(sum(1 for r in rows if r["thread_hit_at_5"]), n),
            "no_result": sum(1 for r in rows if r["candidate_count"] == 0),
        }

    by_category = collections.defaultdict(list)
    by_family = collections.defaultdict(list)
    for r in ans:
        by_category[r["category"]].append(r)
        for fam in r["expected_source_family"]:
            by_family[fam].append(r)

    expected_total = sum(len(r["expected_evidence_ids"]) for r in ans)
    cov_items = [c for r in ans for c in r["expected_evidence_coverage"]]
    cov_summary = {
        "expected_evidence_total": expected_total,
        "in_final_v1_evidence": sum(1 for c in cov_items if c["in_final_v1_evidence"]),
        "in_source_thread": sum(1 for c in cov_items if c["in_source_thread"]),
        "linked_to_assertions": sum(1 for c in cov_items if c["linked_to_assertions"] > 0),
        "items_fully_covered": sum(1 for r in ans if all(c["in_final_v1_evidence"] for c in r["expected_evidence_coverage"])),
    }

    report = {
        "schema": "sb.eval.baseline.v1",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "retrieval": {
            "service": "ContextService.search (existing lexical FTS baseline; no embedding/rerank, no ontology index used)",
            "golden_file": str(golden_path.relative_to(ROOT)),
            "golden_sha256": _sha256(golden_path),
            "limit": max(20, args.limit),
            "answerable": summarize(ans),
            "by_category": {k: summarize(v) for k, v in sorted(by_category.items())},
            "by_expected_source": {k: summarize(v) for k, v in sorted(by_family.items())},
            "negative": {
                "n": len(neg),
                "with_any_hits": sum(1 for r in neg if r["returned_count"] > 0),
                "zero_hit": sum(1 for r in neg if r["returned_count"] == 0),
                "note": "负例用于后续回答层/证据充分性评测；当前纯词法检索没有“证据不足”判定，不纳入 hit@k 分母。",
            },
        },
        "ontology_coverage": cov_summary,
        "per_item": per_item,
        "notes": [
            "hit@k 采用 evidence_id 精确命中；expected_evidence_ids 来自 full_v1 中对应断言引用的 self 证据的 source_ref。",
            "thread_hit@5 是辅助指标：命中的证据只要属于该题 source_thread_ids 即算，可能比 evidence hit 宽松。",
            "golden_v1 的题目从 v1 实例所选事实编写，所以 ontology_coverage 的 100% 是构建来源决定的，不代表语义正确率；语义准确率看 audit 抽检。",
            "负例是待确认的无证据候选；absence 目前用关键词扫描 + 全文 FTS 作初筛，不是数学证明。",
        ],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "answerable": report["retrieval"]["answerable"],
        "by_category": report["retrieval"]["by_category"],
        "by_expected_source": report["retrieval"]["by_expected_source"],
        "negative": report["retrieval"]["negative"],
        "ontology_coverage": cov_summary,
        "out": str(out),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
