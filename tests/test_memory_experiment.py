from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from pipeline.export_memory_repo import add_json, add_lines, export, resolve_window, validate_files
from pipeline.run_memory_experiment import FIXTURE, build


def read_index(root, name):
    return [json.loads(line) for line in (root / f"indexes/{name}.jsonl").read_text(encoding="utf-8").split("\n") if line]


def follow(root, ref):
    text = (root / ref["path"]).read_text(encoding="utf-8")
    record = json.loads(text.split("\n")[ref["line"] - 1] if "line" in ref else text)
    if (record["type"], record["id"]) != (ref["type"], ref["id"]):
        raise AssertionError(f"reference mismatch: {ref}")
    return record


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="memory test #")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def synthetic(self):
        return json.loads(FIXTURE.read_text(encoding="utf-8"))

    def write_input(self, fixture):
        path = self.root / "explicit-input.json"
        add_json(path, fixture)
        return path

    def test_public_fixture_two_file_only_paths_to_same_raw_evidence(self):
        out = self.root / "run"
        report = build(FIXTURE, out)
        memory = self.root / "copied-memory"
        shutil.copytree(out / "memory_repo", memory)
        self.assertEqual(report["messages_by_dataset"], {"ai": 4, "wechat": 3})
        self.assertEqual(report["windows_by_dataset"], {"ai": 1, "wechat": 1})
        self.assertEqual(report["window_resolution"], {"original_window": 2})
        self.assertEqual(report["record_counts"]["entity"], 6)
        self.assertEqual(report["broken_pointers"], 0)
        self.assertEqual(report["verified_pointers"], 121)
        self.assertEqual(validate_files(memory), report["verified_pointers"])
        self.assertFalse(any(p.suffix in {".py", ".db"} for p in memory.rglob("*")))
        for view, n in {"memory": 1, "knowledge": 1, "profile": 1, "evolution": 2, "relationships": 1}.items():
            self.assertEqual(len(read_index(memory, view)), n)

        by_change = next(x["target"] for x in read_index(memory, "evolution") if x["target"]["type"] == "change")
        entity = next(x for x in read_index(memory, "entities") if x["name"] == "发布时间")
        by_entity = []
        for edge in entity["related"]:
            if edge["relation"] == "topic_of_assertion":
                for step in follow(memory, edge["target"])["evolution_steps"]:
                    by_entity.extend(follow(memory, step)["changes"])
        self.assertEqual(by_entity, [by_change, by_change])
        change = follow(memory, by_change)
        self.assertEqual(change["reason"], "未说明")
        for field, expected_value, expected_source in (
            ("from_step", "周三", "星桥项目先定周三发布。"),
            ("to_step", "周五", "星桥项目改为周五发布。"),
        ):
            step = follow(memory, change[field])
            assertion = follow(memory, step["assertion"])
            evidence = follow(memory, assertion["evidence_refs"][0])
            message = follow(memory, evidence["source_ref"])
            window = follow(memory, follow(memory, assertion["thread"])["window"])
            self.assertEqual(step["value"], expected_value)
            self.assertEqual((assertion["speaker"], message["role"]), ("self", "user"))
            self.assertEqual(message["text"], expected_source)
            self.assertIn(evidence["source_ref"], window["message_refs"])

        entry = follow(memory, read_index(memory, "knowledge")[0]["target"])
        blocks = {b["attribution"]: b for b in (follow(memory, ptr) for ptr in entry["blocks"])}
        ai_reference = follow(memory, blocks["ai_reference"]["citations"][0])
        self.assertEqual(follow(memory, ai_reference["source_ref"])["role"], "assistant")
        other = follow(memory, blocks["other_statement"]["citations"][0])
        self.assertEqual(other["owner"], "other")
        observation = follow(memory, read_index(memory, "relationships")[0]["target"])
        self.assertEqual(observation["identity_status"], "display_name_only")
        self.assertEqual(follow(memory, observation["participations"][0]["source_ref"])["role"], "contact")
        state = follow(memory, read_index(memory, "profile")[0]["target"])
        self.assertIsNone(state["valid_to"])
        self.assertEqual(follow(memory, state["basis"])["text"], state["quote"])

        package = self.root / "snapshot.zip"
        export(out / "assembly.db", self.root / "second-snapshot", package)
        with ZipFile(package) as zipped:
            self.assertIsNone(zipped.testzip())
            self.assertIn("second-snapshot/START.txt", zipped.namelist())
            self.assertFalse(any(name.endswith((".py", ".db")) for name in zipped.namelist()))
        with self.assertRaises(FileExistsError):
            build(FIXTURE, out)

    def test_custom_source_only_uses_native_windowing_and_does_not_invent_records(self):
        doc = self.synthetic()
        doc = {"schema": doc["schema"], "conversations": doc["conversations"]}
        ai, wx = doc["conversations"]
        ai["messages"] = [{"seq": i, "at": "2026-01-12T09:00:00+08:00", "role": "user", "text": f"第{i}个回合"}
                          for i in range(14)]
        wx["messages"] = [{"id": i, "at": "2026-01-13T01:00:00+08:00", "role": "user", "text": f"第{i}条消息"}
                          for i in range(1, 102)]
        report = build(self.write_input(doc), self.root / "run")
        self.assertEqual(report["messages_by_dataset"], {"ai": 14, "wechat": 101})
        self.assertEqual(report["windows_by_dataset"], {"ai": 2, "wechat": 2})
        self.assertEqual(report["record_counts"].get("assertion", 0), 0)
        self.assertEqual(set(report["views"].values()), {0})
        windows = [json.loads(line) for line in (self.root / "run/windows.jsonl").read_text(encoding="utf-8").splitlines()]
        groups = [w for w in windows if w["dataset"] == "wechat"]
        self.assertEqual([w["message_count"] for w in groups], [100, 41])
        self.assertEqual(groups[1]["message_refs"][0], "wechat:61")
        self.assertEqual(groups[0]["day"], "2026-01-12")  # UTC, not the host timezone
        ai_windows = [w for w in windows if w["dataset"] == "ai"]
        self.assertEqual(ai_windows[0]["message_count"], 10)
        self.assertTrue(set(ai_windows[0]["message_refs"]) & set(ai_windows[1]["message_refs"]))

    def test_rejects_quote_drift_before_publishing_any_output(self):
        doc = self.synthetic()
        doc["conversations"][0]["messages"][0]["text"] = "星桥项目先定周四发布。"
        out = self.root / "invalid-run"
        with self.assertRaisesRegex(ValueError, "quote"):
            build(self.write_input(doc), out)
        self.assertFalse(out.exists())

    def test_rejects_assistant_quote_as_self_evidence(self):
        doc = self.synthetic()
        quote = doc["conversations"][0]["messages"][1]["text"]
        doc["candidates"][0]["output"]["threads"][0]["assertions"][0]["evidence"] = [{"m": "m1", "quote": quote}]
        with self.assertRaisesRegex(ValueError, "assistant"):
            build(self.write_input(doc), self.root / "invalid-run")

    def test_rejects_broken_pointer_to_wrong_physical_line_or_type(self):
        message = {"type": "message", "id": "m1", "text": "多行\n正文\u2028分隔"}
        add_lines(self.root / "sources/sample.jsonl", [message, {**message, "id": "m2"}])
        target = {"type": "message", "id": "m2", "path": "sources/sample.jsonl", "line": 2}
        evidence = self.root / "records/sample.json"
        add_json(evidence, {"type": "evidence", "id": "e1", "source_ref": target})
        self.assertEqual(validate_files(self.root), 1)
        for mutation in ({"line": 1}, {"type": "entry"}, {"path": "../sources/sample.jsonl"}):
            with self.subTest(mutation=mutation):
                add_json(evidence, {"type": "evidence", "id": "e1", "source_ref": {**target, **mutation}})
                with self.assertRaisesRegex(ValueError, "broken pointer"):
                    validate_files(self.root)

    def test_missing_origin_requires_opt_in_and_unique_containment(self):
        thread = {"thread_id": "t1", "dataset": "ai", "window_id": "origin", "session_id": "session"}
        windows = {"container": {"dataset": "ai", "session_id": "session", "positions": {"m": 0}}}
        by_ref = {"m": {"container"}}
        with self.assertRaisesRegex(ValueError, "unsupported missing window"):
            resolve_window(thread, {"m"}, windows, by_ref)
        self.assertEqual(resolve_window(thread, {"m"}, windows, by_ref, allow_containing=True),
                         ("container", "verified_containing_demo_window"))
        windows["ambiguous"] = windows["container"]
        by_ref["m"].add("ambiguous")
        with self.assertRaisesRegex(ValueError, "expected one checked window"):
            resolve_window(thread, {"m"}, windows, by_ref, allow_containing=True)


if __name__ == "__main__":
    unittest.main()
