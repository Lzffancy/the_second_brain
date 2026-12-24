#!/usr/bin/env python
"""AI 对话本体覆盖账本：每个 AI 窗口去了哪里、为什么没有产出。

只读 windows.jsonl / full_v1/raw / brain.db，输出：
  data/ontology/final_v1/ai_window_coverage.jsonl   每窗口一行
  data/ontology/final_v1/ai_coverage_summary.json   聚合数字
不调用模型，不改任何源数据。重跑安全。
"""
from __future__ import annotations

import glob
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "data" / "full_run_20261222" / "windows.jsonl"
RAW_DIR = ROOT / "data" / "ontology" / "full_v1" / "raw"
BRAIN_DB = ROOT / "data" / "brain.db"
OUT_DIR = ROOT / "data" / "ontology" / "final_v1"
ARTIFACT_MARKS = ("/compact", "Primary Request and Intent", "Please continue based on the summarized context above")


def bucket(n: int) -> str:
    if n < 30:
        return "<30"
    if n < 100:
        return "30-100"
    if n < 300:
        return "100-300"
    if n < 1000:
        return "300-1000"
    return ">=1000"


def main() -> int:
    wins = {}
    with WINDOWS.open(encoding="utf-8") as fh:
        for line in fh:
            w = json.loads(line)
            if w.get("source_type") == "ai_chat":
                wins[w["window_id"]] = w
    threads_by_win: dict[str, int] = {}
    assertions_by_win: dict[str, int] = {}
    for f in glob.glob(str(RAW_DIR / "ai_*.json")):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        content = d.get("content")
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
        except Exception:
            parsed = {}
        ths = parsed.get("threads", []) if isinstance(parsed, dict) else []
        threads_by_win[d["window_id"]] = len(ths)
        assertions_by_win[d["window_id"]] = sum(len(t.get("assertions", [])) for t in ths)

    brain = sqlite3.connect(BRAIN_DB.resolve().as_uri() + "?mode=ro", uri=True)
    conv_info = {r[0]: (r[1], r[2]) for r in brain.execute("select id, title, platform from conversations")}
    msg_cache: dict[str, list] = {}
    for cid in {w["conv_id"] for w in wins.values()}:
        msg_cache[cid] = brain.execute(
            "select seq, role, content from messages where conversation_id=? order by seq", (cid,)).fetchall()

    rows = []
    for wid, w in sorted(wins.items()):
        cid = w["conv_id"]
        start = int(w["start_ref"].rsplit("#", 1)[1])
        end = int(w["end_ref"].rsplit("#", 1)[1])
        seg = [(r[1], r[2] or "") for r in msg_cache.get(cid, []) if start <= r[0] <= end]
        user_chars = sum(len(t) for role, t in seg if role == "user")
        asst_chars = sum(len(t) for role, t in seg if role == "assistant")
        title, platform = conv_info.get(cid, ("", w.get("chat") or ""))
        if wid not in threads_by_win:
            status = "deferred_large"
            n_threads = n_assertions = 0
        elif threads_by_win[wid] == 0:
            status = "zero_threads"
            n_threads = n_assertions = 0
        else:
            status = "thread_extracted"
            n_threads = threads_by_win[wid]
            n_assertions = assertions_by_win[wid]
        text = w.get("text") or ""
        rows.append({
            "window_id": wid, "conv_id": cid, "platform": platform, "title": title[:80],
            "date": w.get("date"), "chars": w.get("chars"), "user_chars": user_chars,
            "assistant_chars": asst_chars, "user_chars_bucket": bucket(user_chars),
            "status": status, "thread_count": n_threads, "assertion_count": n_assertions,
            "has_compaction_artifact": any(m in text for m in ARTIFACT_MARKS),
        })

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "ai_window_coverage.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    by_status = Counter(r["status"] for r in rows)
    by_platform = defaultdict(Counter)
    for r in rows:
        by_platform[r["platform"]][r["status"]] += 1
        by_platform[r["platform"]]["windows"] += 1
        if r["has_compaction_artifact"]:
            by_platform[r["platform"]]["artifact"] += 1
    zero = [r for r in rows if r["status"] == "zero_threads"]
    zero_buckets = Counter(r["user_chars_bucket"] for r in zero)

    convs = Counter()
    conv_status = {}
    for r in rows:
        convs[r["conv_id"]] += 1
        conv_status.setdefault(r["conv_id"], set()).add(r["status"])
    conv_summary = Counter()
    for cid, st in conv_status.items():
        if "thread_extracted" in st:
            conv_summary["covered"] += 1
        elif st == {"deferred_large"}:
            conv_summary["only_deferred"] += 1
        else:
            conv_summary["zero_all_windows"] += 1

    summary = {
        "ai_windows": len(rows),
        "ai_convs": len(convs),
        "windows_by_status": dict(by_status),
        "convs_by_status": dict(conv_summary),
        "threads_from_ai": sum(r["thread_count"] for r in rows),
        "assertions_from_ai": sum(r["assertion_count"] for r in rows),
        "deferred_large": {
            "windows": sum(1 for r in rows if r["status"] == "deferred_large"),
            "chars": sum(r["chars"] for r in rows if r["status"] == "deferred_large"),
        },
        "zero_thread_windows": {
            "windows": len(zero),
            "chars": sum(r["chars"] for r in zero),
            "user_chars_buckets": dict(zero_buckets),
            "with_compaction_artifact": sum(1 for r in zero if r["has_compaction_artifact"]),
            "convs_with_at_least_one_zero": len({r["conv_id"] for r in zero}),
        },
        "artifact_windows_by_platform": dict(Counter(r["platform"] for r in rows if r["has_compaction_artifact"])),
        "by_platform": {k: dict(v) for k, v in by_platform.items()},
    }
    (OUT_DIR / "ai_coverage_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
