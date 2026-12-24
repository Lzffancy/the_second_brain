#!/usr/bin/env python
"""在不重新调用模型的前提下，用当前 normalize 规则重放已保存的原始响应。

用途：修复抽取归一化规则（如证据引用规则、局部 id 容错）后，重建
data/ontology/<run>/instances/*.md、threads.jsonl 与 windows/*.json 的状态。
不删除 raw/。重新校验由 extract_ontology.py 的下一次运行或 validate_output_dir 完成。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.extract_ontology import (  # noqa: E402
    WINDOWS_PATH, build_window_input, normalize_window, parse_json_output,
    thread_to_markdown, validate_output_dir,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="用当前归一化规则从 raw 响应重建 ontology 实例")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-validate", action="store_true")
    args = ap.parse_args()
    out = (ROOT / args.out).resolve() if not Path(args.out).is_absolute() else Path(args.out)
    raw_dir = out / "raw"
    if not raw_dir.exists():
        print(f"找不到 raw 目录：{raw_dir}")
        return 1
    raws = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in raw_dir.glob("*.json")}
    wanted = set(raws)
    windows: dict[str, dict] = {}
    with WINDOWS_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                w = json.loads(line)
            except Exception:
                continue
            if w.get("window_id") in wanted:
                windows[w["window_id"]] = w
    print(f"重建 {len(raws)} 个 raw 响应（找到窗口 {len(windows)}）")

    # 清空派生实例（不碰 raw）
    if (out / "instances").exists():
        shutil.rmtree(out / "instances")
    (out / "instances").mkdir(parents=True, exist_ok=True)
    jsonl = out / "threads.jsonl"
    if jsonl.exists():
        jsonl.unlink()
    cache_dir = out / "windows"
    cache_dir.mkdir(parents=True, exist_ok=True)

    status_counts: dict[str, int] = {}
    for wid, raw in raws.items():
        w = windows.get(wid)
        oldpath = cache_dir / f"{wid}.json"
        try:
            old = json.loads(oldpath.read_text(encoding="utf-8")) if oldpath.exists() else {}
        except Exception:
            old = {}
        if not w:
            continue
        rec = {
            **{k: old.get(k) for k in ("window_id", "source_type", "date", "model", "thinking") if old.get(k) is not None},
            "window_id": wid, "source_type": w.get("source_type"), "date": w.get("date"),
            "model": raw.get("model") or old.get("model"),
            "prompt_version": raw.get("prompt_version") or old.get("prompt_version"),
            "usage": old.get("usage") or raw.get("usage") or {},
            "seconds": old.get("seconds") or raw.get("seconds"),
            "finish_reason": raw.get("finish_reason"),
            "issues": [], "thread_count": 0, "assertion_count": 0, "evidence_count": 0,
        }
        if raw.get("finish_reason") != "stop":
            rec["status"] = "error"
            rec["issues"] = [f"finish_reason={raw.get('finish_reason')}"]
        else:
            try:
                obj = parse_json_output(raw.get("content") or "")
                msgs, meta = build_window_input(w)
                threads, issues = normalize_window(w, obj, meta)
                rec["issues"] = issues
                rec["thread_count"] = len(threads)
                rec["assertion_count"] = sum(len(t["assertions"]) for t in threads)
                rec["evidence_count"] = sum(len(t["evidence"]) for t in threads)
                for th in threads:
                    th["_extractor"] = {
                        "model": rec["model"], "prompt_version": rec["prompt_version"],
                        "window_id": wid,
                    }
                    (out / "instances" / f"{th['id']}.md").write_text(thread_to_markdown(th), encoding="utf-8")
                    with jsonl.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(th, ensure_ascii=False) + "\n")
                rec["thread_ids"] = [t["id"] for t in threads]
                rec["status"] = "ok" if not issues else "partial"
            except Exception as exc:  # noqa: BLE001
                rec["status"] = "error"
                rec["issues"] = [f"{type(exc).__name__}: {exc}"]
        oldpath.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        status_counts[rec["status"]] = status_counts.get(rec["status"], 0) + 1
    print("重建状态：", status_counts)
    if not args.no_validate:
        v = validate_output_dir(out)
        print(f"校验：{v['passed']}/{v['total']} 通过，{v['failed']} 失败")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
