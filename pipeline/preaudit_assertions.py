#!/usr/bin/env python
"""AI 预审 audit_v1 的 Assertion（P0 语义质量基线，非最终人工裁定）。

输入：data/eval/audit_v1.jsonl（private）
输出：data/eval/audit_v1_preaudit.jsonl + data/eval/audit_v1_preaudit_report.json

用更强的 deepseek-v4-pro 对每条断言做「关于我 / 证据支持 / 类型 / 时间 / 采纳」判断。
这不是人工 golden label；报告里必须标注 reviewer=ai_preaudit。
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.extract_ontology import call_deepseek, load_api_key  # noqa: E402

DEFAULT_IN = ROOT / "data" / "eval" / "audit_v1.jsonl"
DEFAULT_OUT = ROOT / "data" / "eval" / "audit_v1_preaudit.jsonl"
RAW_DIR = ROOT / "data" / "eval" / "_preaudit_raw"

SYSTEM = """你是严格、公正的“个人记忆本体”质检员。你的唯一任务：只依据给定的断言、证据原文、线程标题/日期和参考段落，判断这条 Assertion 是否正确。不要用外部知识补全，也不因为文字流畅就判通过。

评审标准：
1. about_me（是否真的在说用户本人）
   - speaker=self 的断言核心应能由用户自己说的话支持；
   - 如果只有 other_human 的消息，要区分：对方明确在讲“我”的事实（例如直接称呼用户、引用用户原话）才可支持；对方讲自己的经历/观点/建议不能算用户的事实或观点；
   - 如果断言把对方/群友的“我认为/我相亲/我养宠物”等说成用户的，判 fail（error_tags 加 misattribution_other）。
2. evidence_support（证据是否实质支持 text）
   - yes：至少有一条证据直接支持核心内容，或证据组合足以推出；
   - partial：核心方向对但超出证据、漏了限定、把推测写成确定；
   - no：没有证据支持，或只有主题词重叠。
   - 不要只因 quote 关键词相同而判支持。请以引文实际表达的意思为准。
3. type_ok：assertion_type 是否合理。把建议/假设当自述事实、把问题当决定、把观点当事件等，判 false。
4. time_ok：event_time/valid_from/as_of 与证据时间、文本语义明显冲突才 false；没有明确时间且无法核实则 null（不扣分）。
5. adoption_ok（只对 epistemic=implicit_adopted）：
   - 用户是否真的接受了该前提/观点，而不只是继续提问、转移话题或询问细节。
   - 只有“顺着 AI 的说法继续问”通常不足以把 AI 的结论当用户观点；若 text 写成坚定决定/长期信念，判 false 并加 adoption_overclaim。
   - 不是 implicit_adopted 时此项为 null。

verdict：
- pass：核心正确、归属正确、类型合理，无实质问题；
- minor：方向基本对但有小幅过度概括/类型略偏差/证据只部分支持/时间不精确，需要修订但不致命；
- fail：核心错误——不关于我、他人观点冒充我、证据不支持、AI 观点当我的、采纳等级过度或无中生有。

error_tags 可用（可多选）：
misattribution_other, assistant_view_as_self, unsupported, overgeneralized, wrong_type,
time_error, adoption_overclaim, context_missing, other。
pass 时 error_tags 必须为 []。

reason 不超过 90 个中文字符，必须指出关键证据事实（不能只写“没问题”）。

仅返回 JSON，不要 markdown：
{"items":[{"audit_id":"a001","verdict":"pass|minor|fail","about_me":"yes|partial|no","evidence_support":"yes|partial|no","type_ok":true,"time_ok":true|null,"adoption_ok":true|null,"error_tags":[],"reason":"..."}]}
每条输入必须恰好返回一条，audit_id 不得遗漏或重复。"""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _compact(item: dict[str, Any]) -> dict[str, Any]:
    a = item["assertion"]
    ev = [
        {"speaker": "我" if e.get("speaker") == "self" else "其他人",
         "quote": e.get("quote"), "time": e.get("time"), "source_ref": e.get("source_ref")}
        for e in (item.get("evidence") or [])
    ]
    d = {
        "audit_id": item["audit_id"],
        "source_type": item["source_type"],
        "thread_title": item["thread_title"],
        "thread_date": item["date"],
        "assertion_type": a.get("assertion_type"),
        "text": a.get("text"),
        "speaker": a.get("speaker"),
        "epistemic": a.get("epistemic"),
        "adoption_level": a.get("adoption_level"),
        "adoption_signals": a.get("adoption_signals") or [],
        "status": a.get("status"),
        "event_time": a.get("event_time"),
        "valid_from": a.get("valid_from"),
        "valid_to": a.get("valid_to"),
        "as_of": a.get("as_of"),
        "stability": a.get("stability"),
        "confidence": a.get("confidence"),
        "topics": a.get("topics") or [],
        "evidence": ev,
    }
    if a.get("epistemic") == "implicit_adopted":
        d["reference_passages"] = [
            {"title": r.get("title"), "excerpt": r.get("excerpt"), "time": r.get("time")}
            for r in (item.get("reference_passages") or [])
        ]
    return d


def _parse(text: str) -> list[dict[str, Any]]:
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else s
        s = s.rsplit("```", 1)[0]
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("no JSON object")
    obj = json.loads(s[i:j + 1])
    items = obj.get("items")
    if not isinstance(items, list):
        raise ValueError("missing items")
    return items


def _run_batch(batch: list[dict[str, Any]], *, api_key: str, model: str,
               thinking: str, tag: str, raw_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    prompt = "请审查以下 " + str(len(batch)) + " 条 Assertion（按给定 JSON 数组）：\n" + json.dumps(
        [_compact(x) for x in batch], ensure_ascii=False)
    res = call_deepseek(SYSTEM, prompt, api_key=api_key, model=model, max_tokens=12000,
                        timeout=300, max_attempts=3, thinking=thinking)
    resp = res["response"]
    choice = resp["choices"][0]
    content = (choice.get("message") or {}).get("content") or ""
    (raw_dir / f"{tag}.json").write_text(json.dumps({
        "tag": tag, "audit_ids": [x["audit_id"] for x in batch],
        "content": content, "usage": resp.get("usage"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    items = _parse(content)
    return items, {"usage": resp.get("usage"), "seconds": res.get("seconds"),
                   "finish_reason": choice.get("finish_reason")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=str(DEFAULT_IN))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--model", default="deepseek-v4-pro")
    ap.add_argument("--thinking", default="high", choices=["disabled", "low", "high", "max"])
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0, help="0=全部；>0 只做前 N 条（调试）")
    args = ap.parse_args()
    items = _read_jsonl(Path(args.inp))
    if args.limit:
        items = items[:args.limit]
    allowed = {"pass", "minor", "fail"}
    valid = {
        "about_me": {"yes", "partial", "no"},
        "evidence_support": {"yes", "partial", "no"},
    }
    batches = [items[i:i + args.batch_size] for i in range(0, len(items), args.batch_size)]
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    api_key = load_api_key()
    collected: dict[str, dict[str, Any]] = {}
    usages = []

    def run_one(idx_batch):
        idx, batch = idx_batch
        tag = f"batch_{idx:03d}"
        got, meta = _run_batch(batch, api_key=api_key, model=args.model,
                               thinking=args.thinking, tag=tag, raw_dir=RAW_DIR)
        return tag, batch, got, meta

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(run_one, (i, b)) for i, b in enumerate(batches)]
        for fut in concurrent.futures.as_completed(futs):
            tag, batch, got, meta = fut.result()
            usages.append({"tag": tag, **meta})
            expected_ids = [x["audit_id"] for x in batch]
            for x in got:
                aid = x.get("audit_id")
                if aid in expected_ids and x.get("verdict") in allowed:
                    x["reviewer"] = "ai_preaudit"
                    x["review_model"] = args.model
                    x["review_thinking"] = args.thinking
                    collected[aid] = x
            print(f"done {tag}: {len(got)} items, total unique {len(collected)}", flush=True)

    missing = [x["audit_id"] for x in items if x["audit_id"] not in collected]
    if missing:
        print("MISSING", missing, flush=True)
    ordered = []
    for it in items:
        aid = it["audit_id"]
        if aid in collected:
            ordered.append(collected[aid])
    out = Path(args.out)
    with out.open("w", encoding="utf-8") as fh:
        for x in ordered:
            fh.write(json.dumps(x, ensure_ascii=False) + "\n")
    # summary
    by_stratum = collections.defaultdict(collections.Counter)
    src_by_id = {it["audit_id"]: it for it in items}
    for aid, x in collected.items():
        by_stratum[src_by_id[aid]["stratum"]][x["verdict"]] += 1
    allc = collections.Counter(x["verdict"] for x in collected.values())
    tags = collections.Counter(t for x in collected.values() for t in (x.get("error_tags") or []))
    report = {
        "schema": "sb.eval.preaudit.report.v1",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "reviewer": "ai_preaudit",
        "model": args.model,
        "thinking": args.thinking,
        "n_expected": len(items),
        "n_labeled": len(collected),
        "missing": missing,
        "verdicts": dict(allc),
        "by_stratum": {k: dict(v) for k, v in by_stratum.items()},
        "error_tags": dict(tags),
        "usage": usages,
    }
    (ROOT / "data" / "eval" / "audit_v1_preaudit_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("n_expected", "n_labeled", "missing", "verdicts", "by_stratum", "error_tags")}, ensure_ascii=False, indent=2))
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
