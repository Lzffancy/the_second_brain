#!/usr/bin/env python
"""构建语义质量审计样本 audit_v1（私有，data/eval/，不进 git）。

设计：
  main：按 source_type 比例抽 60 条（代表总体；AI 只有 1-2 条）；
  risk_implicit_adopted：全部 20 条 implicit_adopted（AI 对话）；
  risk_no_self_evidence：补抽 20 条 speaker=self 但没有任何 self 证据的断言；
  main 已抽到的条目在风险补样里不重复。

不是随机全量评测，不能把混合样本的通过率当总体无偏估计；主样本单独报。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import random
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
FULL = ROOT / "data" / "ontology" / "full_v1" / "threads.jsonl"
DEFAULT_OUT = ROOT / "data" / "eval" / "audit_v1.jsonl"
SEED = 20261223


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _quotas(counts: dict[str, int], n: int) -> dict[str, int]:
    total = sum(counts.values())
    raw = {k: v * n / total for k, v in counts.items()}
    q = {k: math.floor(v) for k, v in raw.items()}
    left = n - sum(q.values())
    for k in sorted(counts, key=lambda k: (-(raw[k] - q[k]), -counts[k], k))[:left]:
        q[k] += 1
    return q


def _sample_stratified(
    rows: list[dict[str, Any]],
    n: int,
    key: Callable[[dict[str, Any]], str],
    rng: random.Random,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in rows:
        groups[key(r)].append(r)
    q = _quotas({k: len(v) for k, v in groups.items()}, n)
    out = []
    for k, group in groups.items():
        out.extend(rng.sample(group, q[k]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    threads = _read_jsonl(FULL)
    rows: list[dict[str, Any]] = []
    for t in threads:
        ev = {e["id"]: e for e in t.get("evidence") or []}
        refs = {r["id"]: r for r in t.get("reference_passages") or []}
        date = (t.get("spans") or [{}])[0].get("start", "")[:10]
        for a in t.get("assertions") or []:
            evs = []
            for eid in a.get("evidence_ids") or []:
                e = ev.get(eid)
                if not e:
                    continue
                evs.append({
                    "id": e["id"], "source_ref": e.get("source_ref"), "speaker": e.get("speaker"),
                    "quote": e.get("quote"), "time": e.get("time"),
                })
            informed = []
            for rid in a.get("informed_by") or []:
                r = refs.get(rid)
                if r:
                    informed.append({
                        "id": rid, "model": r.get("model"), "title": r.get("title"),
                        "excerpt": (r.get("excerpt") or "")[:1600], "time": r.get("time"),
                    })
            rows.append({
                "assertion_id": a["id"], "thread_id": t["id"], "source_type": t["source_type"],
                "thread_title": t["title"], "date": date,
                "assertion": {
                    "assertion_type": a.get("assertion_type"), "text": a.get("text"),
                    "speaker": a.get("speaker"), "epistemic": a.get("epistemic"),
                    "adoption_level": a.get("adoption_level"),
                    "adoption_signals": a.get("adoption_signals") or [],
                    "status": a.get("status"), "event_time": a.get("event_time"),
                    "valid_from": a.get("valid_from"), "valid_to": a.get("valid_to"),
                    "as_of": a.get("as_of"), "stability": a.get("stability"),
                    "confidence": a.get("confidence"), "topics": a.get("topics") or [],
                    "evidence_ids": a.get("evidence_ids") or [],
                    "informed_by": a.get("informed_by") or [],
                    "notes": a.get("notes") or "",
                },
                "evidence": evs,
                "reference_passages": informed,
                "has_self_evidence": any(e["speaker"] == "self" for e in evs),
                "is_implicit_adopted": a.get("epistemic") == "implicit_adopted",
            })

    # 主样本：按 source_type 比例 60 条（AI 约 1 条，随机性可能落到 0-2 条）。
    cnt = collections.Counter(r["source_type"] for r in rows)
    main = _sample_stratified(rows, 60, lambda r: r["source_type"], rng)
    main_ids = {r["assertion_id"] for r in main}

    implicit_all = [r for r in rows if r["is_implicit_adopted"]]
    implicit_add = [r for r in implicit_all if r["assertion_id"] not in main_ids]

    no_self_all = [r for r in rows if not r["has_self_evidence"]]
    no_self_pool = [r for r in no_self_all if r["assertion_id"] not in main_ids]
    no_self_add = _sample_stratified(no_self_pool, 20, lambda r: r["source_type"], rng)

    for r in main:
        r.update({"stratum": "main", "audit_id": None})
    for r in implicit_add:
        r.update({"stratum": "risk_implicit_adopted", "audit_id": None})
    for r in no_self_add:
        r.update({"stratum": "risk_no_self_evidence", "audit_id": None})
    audit = main + implicit_add + no_self_add
    rng.shuffle(audit)
    created = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    for i, r in enumerate(audit, 1):
        r["audit_id"] = f"a{i:03d}"
        r["audit_version"] = "v1"
        r["created_at"] = created

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for r in audit:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    manifest = {
        "schema": "sb.eval.audit_sample.manifest.v1",
        "created_at": created,
        "seed": args.seed,
        "population_assertions": len(rows),
        "population_by_source": dict(cnt),
        "sample_total": len(audit),
        "sample_by_stratum": dict(collections.Counter(r["stratum"] for r in audit)),
        "sample_by_source_stratum": {
            k: dict(v) for k, v in collections.defaultdict(collections.Counter,
            {s: collections.Counter(r["source_type"] for r in audit if r["stratum"] == s)
             for s in sorted({r["stratum"] for r in audit})}).items()
        },
        "sample_types_top": dict(collections.Counter(r["assertion"]["assertion_type"] for r in audit).most_common()),
        "implicit_adopted_in_population": len(implicit_all),
        "implicit_adopted_in_sample": sum(1 for r in audit if r["is_implicit_adopted"]),
        "no_self_in_population": len(no_self_all),
        "no_self_in_sample": sum(1 for r in audit if not r["has_self_evidence"]),
        "notes": [
            "main 为按 source_type 比例的随机样本；风险补样单独统计，不与主样本合并称总体准确率。",
            "audit_v1.jsonl 是私有评测材料，不进 git；不包含真实联系人姓名之外的原样证据仅用于本地审查。",
        ],
    }
    (out.parent / "audit_v1_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
