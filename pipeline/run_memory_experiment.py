"""Rebuild a file-native memory repository offline from explicit source and candidate input."""
from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from ontology import validate
from pipeline import build_final_ontology as final
from pipeline.assemble_memory_store import assemble
from pipeline.export_memory_repo import add_json, add_lines, export, require
from pipeline.extract_ontology import build_user_prompt, build_window_input, normalize_window, parse_json_output, thread_to_markdown

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs/personal-os/experiment-fixture.json"
EMPTY_REVIEW = {"topics": {"candidates": []}, "projects": {"candidates": []}, "persons": {"alias_candidates": []}}


def utc_stamp(value):
    ts = datetime.fromisoformat(value)
    require(ts.utcoffset() is not None, f"timezone required: {value}")
    return ts.astimezone(timezone.utc)


def materialize_sources(root, conversations):
    """Write just the input tables used by the native slicer/validator, under the run directory."""
    data = root / "data"
    (data / "wechat").mkdir(parents=True)
    raw = {}
    with closing(sqlite3.connect(data / "brain.db")) as ai, ai, closing(sqlite3.connect(data / "wechat/wechat.db")) as wx, wx:
        ai.executescript("""CREATE TABLE conversations(id TEXT PRIMARY KEY, platform TEXT, title TEXT, started_at TEXT, source TEXT);
            CREATE TABLE messages(conversation_id TEXT, seq INTEGER, role TEXT, content TEXT, created_at TEXT,
                                  PRIMARY KEY(conversation_id,seq));""")
        wx.executescript("""CREATE TABLE chats(wxid TEXT PRIMARY KEY, name TEXT, kind TEXT, msg_count INTEGER);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, wxid TEXT, ts INTEGER, sender_name TEXT, kind TEXT, text TEXT, source_time TEXT);
            CREATE INDEX by_chat ON messages(wxid,ts,id);""")
        for conv in conversations:
            sid, kind, name, messages = (conv[k] for k in ("id", "source_type", "name", "messages"))
            require(isinstance(sid, str) and bool(sid.strip()) and "#" not in sid, "invalid conversation id")
            require(kind in ("ai_chat", "direct", "group"), f"{sid}: invalid source type")
            require(bool(messages), f"{sid}: empty conversation")
            is_ai = kind == "ai_chat"
            ordered = sorted(messages, key=(lambda m: m["seq"]) if is_ai else (lambda m: (utc_stamp(m["at"]), m["id"])))
            if is_ai:
                ai.execute("INSERT INTO conversations VALUES (?,?,?,?,?)", (
                    sid, name, conv.get("title", name), utc_stamp(ordered[0]["at"]).isoformat(timespec="seconds"), "explicit_input"))
            else:
                wx.execute("INSERT INTO chats VALUES (?,?,?,?)", (sid, name, kind, len(ordered)))
            for msg in ordered:
                ts = utc_stamp(msg["at"])
                stamp = ts.isoformat(timespec="seconds")
                role, text = msg["role"], msg["text"]
                require(isinstance(text, str), f"{sid}: text must be a string")
                number = msg["seq" if is_ai else "id"]
                require(type(number) is int and number >= (0 if is_ai else 1), f"{sid}: invalid message id")
                sender = msg.get("sender", "我" if role == "user" else name)
                require(isinstance(sender, str) and bool(sender.strip()), f"{sid}: sender is required")
                ref = f"brain:{sid}#{number}" if is_ai else f"wechat:{number}"
                require(ref not in raw, f"duplicate message ref: {ref}")
                if is_ai:
                    require(role in ("user", "assistant", "system"), f"{ref}: invalid AI role")
                    ai.execute("INSERT INTO messages VALUES (?,?,?,?,?)", (sid, number, role, text, stamp))
                else:
                    require(role in ("user", "contact") and ((role == "user") == (sender == "我")),
                            f"{ref}: use sender 我 only for the owner; contacts need their display name")
                    wx.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?)", (number, sid, int(ts.timestamp()), sender, "text", text, stamp))
                raw[ref] = {"ref": ref, "dataset": "ai" if is_ai else "wechat", "source": name, "session_id": sid,
                            "sender": sender, "role": role, "sent_at": stamp, "text": text, "kind": "text",
                            "source_path": "data/brain.db" if is_ai else "data/wechat/wechat.db", "source_seq": number}
    return raw


def normalize_replay(root, raw, candidates):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([sys.executable, "-I", "-S", str(ROOT / "pipeline/build_windows_all.py"),
                             "--root", str(root), "--utc"], env=env, encoding="utf-8", capture_output=True)
    if result.returncode:
        raise RuntimeError(f"native windowing failed: {result.stderr.strip()}")
    native = final.read_jsonl(root / "data/full_run_20261222/windows.jsonl")
    anchors = {}
    for item in candidates:
        anchor = item["anchor"]
        require(anchor not in anchors, f"duplicate candidate anchor: {anchor}")
        anchors[anchor] = item["output"]
    seen = set(), set(), set()
    windows, prompts, threads = [], [], []
    by_anchor = {}
    for w in native:
        messages, meta = build_window_input(w, source_root=root, utc=True)
        refs = [m["ref"] for m in meta.values()]
        first, last = raw[refs[0]], raw[refs[-1]]
        anchor = first["ref"]
        win = {"window_id": w["window_id"], "dataset": first["dataset"], "session_id": first["session_id"],
               "day": w["date"], "start_at": first["sent_at"], "end_at": last["sent_at"],
               "message_count": len(refs), "chars": w["chars"], "message_refs": refs}
        windows.append(win)
        prompts.append({"window_id": w["window_id"], "anchor": anchor, "message_refs": {k: m["ref"] for k, m in meta.items()},
                        "prompt": build_user_prompt(w, messages)})
        if anchor not in anchors:
            continue
        require(anchor not in by_anchor, f"candidate anchor matches multiple windows: {anchor}")
        output = parse_json_output(json.dumps(anchors[anchor], ensure_ascii=False))
        normalized, issues = normalize_window(w, output, meta)
        require(not issues and len(normalized) == len(output["threads"]), f"{anchor}: {issues}")
        for thread in normalized:
            md = root / "validated" / (thread["id"] + ".md")
            md.parent.mkdir(exist_ok=True)
            md.write_text(thread_to_markdown(thread), encoding="utf-8")
            problems = validate.validate_file(md, *seen, source_root=root)
            require(not problems, f"{anchor}: ontology validation failed: {problems}")
        by_anchor[anchor] = normalized
        threads.extend(normalized)
    require(anchors.keys() == by_anchor.keys(), f"candidate anchors did not match native windows: {sorted(anchors.keys() - by_anchor.keys())}")
    add_lines(root / "window-prompts.jsonl", prompts)
    return windows, threads, by_anchor


def resolve_curation(curation, bindings, by_anchor):
    """Resolve explicit symbolic record IDs without rewriting free text."""
    targets = {}
    kinds = {"assertion": "assertions", "reference": "reference_passages", "branch": "branches", "evidence": "evidence"}
    for key, selector in bindings.items():
        anchor, kind = selector["anchor"], selector["kind"]
        thread, index = selector.get("thread", 0), selector["index"]
        require(type(thread) is int and thread >= 0 and type(index) is int and index >= 0, f"invalid binding index: {key}")
        try:
            row = by_anchor[anchor][thread][kinds[kind]][index]
        except (IndexError, KeyError) as exc:
            raise ValueError(f"unresolved binding: {key}") from exc
        targets[f"@{key}"] = (kind, row["id"])

    def resolve(value, kind):
        if not value.startswith("@"):
            return value
        require(value in targets and targets[value][0] == kind, f"unknown or mistyped {kind} binding: {value}")
        return targets[value][1]

    for entry in curation.get("entries", []):
        for block in entry["blocks"]:
            for citation in block["citations"]:
                citation["id"] = resolve(citation["id"], citation["kind"])
    for group, field in (("steps", "assertion_id"), ("changes", "basis_assertion_id")):
        for item in curation.get("evolution", {}).get(group, []):
            item[field] = resolve(item[field], "assertion")
    return curation


def build(input_path, out):
    out = Path(out).resolve()
    if out.exists():
        raise FileExistsError(f"choose a fresh output directory: {out}")
    doc = json.loads(Path(input_path).read_text(encoding="utf-8"))
    require(doc["schema"] == "personal-os.replay.v1", "unsupported experiment input schema")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".replay-", dir=out.parent) as temp:
        root = Path(temp) / "result"
        raw = materialize_sources(root, doc["conversations"])
        windows, threads, by_anchor = normalize_replay(root, raw, doc.get("candidates", []))
        add_lines(root / "messages.jsonl", raw.values())
        add_lines(root / "windows.jsonl", windows)
        add_lines(root / "threads.jsonl", threads)
        add_json(root / "review.json", doc.get("review", EMPTY_REVIEW))
        add_json(root / "feedback.json", doc.get("feedback", {"decisions": {}}))
        with redirect_stdout(io.StringIO()):
            final.main(full=root / "threads.jsonl", review_path=root / "review.json",
                       feedback_path=root / "feedback.json", out=root / "ontology")
        summary = json.loads((root / "ontology/summary.json").read_text(encoding="utf-8"))
        require(not any(summary["orphans"].values()), f"native ontology has orphan rows: {summary['orphans']}")
        curation = resolve_curation(doc.get("curation", {}), doc.get("bindings", {}), by_anchor)
        add_json(root / "curation-resolved.json", curation)
        assemble(root / "assembly.db", root / "ontology/ontology.db", list(raw.values()), windows, curation)
        report = export(root / "assembly.db", root / "memory_repo", coverage_note=(
            f"Offline replay; candidates supplied for {len(by_anchor)}/{len(windows)} native windows. "
            "L3 uses explicit curation, not an online model. No extraction accuracy claim."))
        root.rename(out)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=FIXTURE, type=Path, help="Replay JSON; defaults to the public synthetic fixture")
    parser.add_argument("--out", required=True, type=Path, help="New build directory (not overwritten)")
    args = parser.parse_args()
    print(json.dumps(build(args.input, args.out), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
