#!/usr/bin/env python
"""汇总 audit_v1 的 AI 预审结果：verdict 分布、分层、错误标签、Wilson 区间。

输出 data/eval/audit_v1_summary.json（private）。
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "data" / "eval"


def read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in p.open(encoding="utf-8") if line.strip()]


def wilson(k: int, n: int, z: float = 1.96) -> list[float]:
    if not n:
        return []
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0, c - h) * 100, 1), round(min(1, c + h) * 100, 1)]


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    v = collections.Counter(r["_p"]["verdict"] for r in rows)
    out = {
        "n": n,
        "verdicts": {k: v.get(k, 0) for k in ("pass", "minor", "fail")},
        "pass_pct": round(v.get("pass", 0) / n * 100, 1) if n else None,
        "pass_or_minor_pct": round((v.get("pass", 0) + v.get("minor", 0)) / n * 100, 1) if n else None,
        "fail_pct": round(v.get("fail", 0) / n * 100, 1) if n else None,
        "pass_pct_wilson_95ci": wilson(v.get("pass", 0), n),
        "fail_pct_wilson_95ci": wilson(v.get("fail", 0), n),
        "error_tags": dict(collections.Counter(t for r in rows for t in (r["_p"].get("error_tags") or []))),
    }
    return out


def main() -> int:
    audit = {x["audit_id"]: x for x in read_jsonl(EVAL / "audit_v1.jsonl")}
    pre = {x["audit_id"]: x for x in read_jsonl(EVAL / "audit_v1_preaudit.jsonl")}
    rows = []
    for aid, a in audit.items():
        p = pre.get(aid)
        if not p:
            continue
        rows.append({"_a": a, "_p": p})
    report_path = EVAL / "audit_v1_preaudit_report.json"
    pre_meta = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    strata = ["main", "risk_implicit_adopted", "risk_no_self_evidence"]
    by_stratum = {s: summarize([r for r in rows if r["_a"]["stratum"] == s]) for s in strata}
    # main by source/type for error localization
    main = [r for r in rows if r["_a"]["stratum"] == "main"]
    main_by_source = {}
    for s in sorted({r["_a"]["source_type"] for r in main}):
        main_by_source[s] = summarize([r for r in main if r["_a"]["source_type"] == s])
    main_by_type = {}
    for t in sorted({r["_a"]["assertion"]["assertion_type"] for r in main}):
        main_by_type[t] = summarize([r for r in main if r["_a"]["assertion"]["assertion_type"] == t])
    main_with_self = [r for r in main if r["_a"]["has_self_evidence"]]
    main_no_self = [r for r in main if not r["_a"]["has_self_evidence"]]
    allv = collections.Counter(r["_p"]["verdict"] for r in rows)
    out = {
        "schema": "sb.eval.audit_summary.v1",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "reviewer": "ai_preaudit (deepseek-v4-pro, thinking=high) — NOT human adjudication",
        "sample": "audit_v1: 60 main (source-proportional random) + 20 all implicit_adopted + 20 no-self-evidence risk supplement",
        "n": len(rows),
        "overall_mixed_not_population_estimate": {"verdicts": {k: allv.get(k, 0) for k in ("pass", "minor", "fail")}},
        "by_stratum": by_stratum,
        "main_by_source": main_by_source,
        "main_by_type": main_by_type,
        "main_sensitivity": {
            "with_self_evidence": summarize(main_with_self),
            "without_self_evidence": summarize(main_no_self),
        },
        "main_interpretation": {
            "strict_pass": by_stratum["main"]["pass_pct"],
            "needs_edit_or_more_context": round(by_stratum["main"]["verdicts"]["minor"] / by_stratum["main"]["n"] * 100, 1),
            "fatal": by_stratum["main"]["fail_pct"],
            "note": "main 的严格通过率 68.3% 与 fatal 6.7% 基于 AI 预审，不是人工终裁；n=60，95% CI 很宽。",
        },
        "preaudit_meta": {k: pre_meta.get(k) for k in ("n_expected", "n_labeled", "missing", "model", "thinking")},
        "warnings": [
            "AI 预审只作初筛/风险量化，不可当人类 ground truth；下一步需要人审确认（尤其 minor/fail）。",
            "main 是 source 比例随机样本，n=60；risk strata 是额外补样，不可混合后直接当总体比例。",
            "audit 的 evidence 是完整 quote，但没有整段上下文；context_missing 一类可能因摘录边界被低估/高估。",
        ],
    }
    (EVAL / "audit_v1_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("n", "by_stratum", "main_sensitivity", "main_interpretation")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
