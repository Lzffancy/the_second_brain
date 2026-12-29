from __future__ import annotations

import json
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from pipeline.build_public_memory_demo import PUBLISHED, build_public, check_public_text
from pipeline.export_memory_repo import validate_files


class LinkCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.hrefs, self.tags = [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for key, value in attrs:
            if key == "id":
                self.ids.append(value)
            elif key == "href":
                self.hrefs.append(value)


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]


def follow(root, ref):
    path = root / ref["path"]
    row = read_rows(path)[ref["line"] - 1] if "line" in ref else json.loads(path.read_text(encoding="utf-8"))
    if (row["type"], row["id"]) != (ref["type"], ref["id"]):
        raise AssertionError(f"reference mismatch: {ref}")
    return row


class PublicMemoryDemoTests(unittest.TestCase):
    def test_published_files_are_complete_and_reproducible(self):
        with tempfile.TemporaryDirectory(prefix="redacted-memory-") as tmp:
            out = Path(tmp) / "built"
            report = build_public(out)
            self.assertEqual(report["verified_pointers"], 235)
            self.assertEqual(report["broken_pointers"], 0)
            self.assertEqual(report["messages_by_dataset"], {"ai": 7, "wechat": 6})
            self.assertEqual(report["record_counts"]["thread"], 6)
            self.assertEqual(report["record_counts"]["entity"], 10)
            self.assertTrue(all(report["views"].values()))
            self.assertEqual(report["publication"]["kind"], "real_source_paraphrase")

            def tree(root):
                files = {}
                for p in root.rglob("*"):
                    if p.is_file():
                        self.assertIn(p.suffix, {".html", ".txt", ".jsonl", ".json"})
                        files[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
                return files

            self.assertEqual(tree(out), tree(PUBLISHED))
            self.assertEqual(validate_files(PUBLISHED / "memory_repo"), 235)

    def test_two_static_routes_keep_paraphrase_and_attribution(self):
        root = PUBLISHED / "memory_repo"
        change = next(i["target"] for i in read_rows(root / "indexes/evolution.jsonl") if i["target"]["type"] == "change")
        topic = next(i for i in read_rows(root / "indexes/entities.jsonl") if i["name"] == "标题措辞")
        assertions = [follow(root, e["target"]) for e in topic["related"] if e["relation"] == "topic_of_assertion"]
        changes = [p for a in assertions for s in a["evolution_steps"] for p in follow(root, s)["changes"]]
        self.assertEqual(changes, [change, change])
        change_row = follow(root, change)
        self.assertEqual(change_row["reason"], "未说明")
        for key in ("from_step", "to_step"):
            assertion = follow(root, follow(root, change_row[key])["assertion"])
            evidence = follow(root, assertion["evidence_refs"][0])
            raw = follow(root, evidence["source_ref"])
            self.assertEqual((evidence["quote_kind"], raw["text_kind"], raw["role"]), ("paraphrase", "paraphrase", "user"))
            self.assertIn(evidence["quote"], raw["text"])
        knowledge = follow(root, read_rows(root / "indexes/knowledge.jsonl")[0]["target"])
        ai, owner = [follow(root, b) for b in knowledge["blocks"]]
        ref = follow(root, ai["citations"][0])
        self.assertEqual(ref["excerpt_kind"], "paraphrase")
        self.assertEqual(follow(root, ref["source_ref"])["role"], "assistant")
        self.assertEqual(follow(root, owner["citations"][0])["speaker"], "self")
        for item in read_rows(root / "indexes/relationships.jsonl"):
            self.assertEqual(follow(root, item["target"])["identity_status"], "display_name_only")

    def test_offline_html_links_resolve_without_network(self):
        html = LinkCollector()
        html.feed((PUBLISHED / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(len(html.ids), len(set(html.ids)))
        self.assertNotIn("script", html.tags)
        self.assertNotIn("iframe", html.tags)
        self.assertGreater(len(html.hrefs), 200)
        for link in html.hrefs:
            self.assertIsNotNone(link)
            self.assertNotIn("://", link)
            if link.startswith("#"):
                self.assertIn(link[1:], html.ids)
            else:
                self.assertTrue((PUBLISHED / link).is_file(), link)

    def test_obvious_private_data_patterns_are_blocked(self):
        for value in ("2025-03-04T01:23:00Z", "wechat:98765", "brain:localhost#2", "sample@example.test", "room@chatroom", "wxid_test"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                check_public_text("test", value)


if __name__ == "__main__":
    unittest.main()
