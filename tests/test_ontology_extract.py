"""Ontology 语义抽取的纯函数测试（不调用 API）。"""
from __future__ import annotations

import unittest

from pipeline.extract_ontology import (
    NormalizeError, _resolve_m, _validate_spans, normalize_window, parse_json_output,
    thread_to_markdown,
)


def _meta_wechat():
    return {
        "m0": {"ref": "wechat:1", "who": "me", "speaker": "self", "time": "2026-01-01T10:00:00+08:00",
               "text": "我喜欢徒步，周末常去爬山。"},
        "m1": {"ref": "wechat:2", "who": "other", "speaker": "other_human", "time": "2026-01-01T10:01:00+08:00",
               "text": "我也喜欢，下次一起。"},
        "m2": {"ref": "wechat:3", "who": "me", "speaker": "self", "time": "2026-01-01T10:02:00+08:00",
               "text": "好，下周六去。"},
    }


def _window(source_type="direct"):
    return {
        "window_id": "wx_test_1", "source_type": source_type, "date": "2026-01-01",
        "wxid": "wx_friend", "conv_id": "", "chat": "朋友", "start": "2026-01-01T10:00:00+08:00",
        "end": "2026-01-01T10:02:00+08:00", "text_chars": 100,
    }


def _thread_payload():
    return {"threads": [{
        "title": "约周末徒步", "thread_kind": "mixed", "topics": ["徒步"], "projects": [],
        "confidence": "medium", "spans": [{"start": 0, "end": "m2"}],
        "branches": [{
            "title": "对方也喜欢", "branch_type": "elaboration", "owner": "other",
            "summary": "对方也喜欢徒步", "relation_to_main": "同一话题",
            "spans": [{"m": "m1"}], "evidence": [{"m": "1", "quote": "我也喜欢"}],
        }],
        "assertions": [{
            "assertion_type": "preference", "text": "我喜欢徒步，周末常去爬山。",
            "epistemic": "self_stated", "adoption_level": "endorsed", "adoption_signals": [],
            "status": "current", "event_time": None, "valid_from": "2026-01-01", "valid_to": None,
            "as_of": "2026-01-01", "stability": "recurring", "confidence": "high",
            "topics": ["徒步"], "evidence": [{"m": 0, "quote": "我喜欢徒步"}],
            "informed_by": [], "notes": "",
        }],
    }]}


class OntologyExtractTest(unittest.TestCase):
    def test_parse_json_and_resolve_local_ids(self):
        self.assertEqual(parse_json_output("```json\n{\"threads\": []}\n```"), {"threads": []})
        with self.assertRaises(NormalizeError):
            parse_json_output("not json")
        meta = _meta_wechat()
        self.assertEqual(_resolve_m("0", meta), "m0")
        self.assertEqual(_resolve_m(2, meta), "m2")
        self.assertIsNone(_resolve_m("m99", meta))
        spans = _validate_spans([{"m": "m1"}], meta, "spans")
        self.assertEqual(spans[0]["start_ref"], "wechat:2")
        spans = _validate_spans([{"start": "m0", "end": "m2"}], meta, "spans")
        self.assertEqual(spans[0]["end_ref"], "wechat:3")
        with self.assertRaises(NormalizeError):
            _validate_spans([{"start": "m2", "end": "m0"}], meta, "spans")

    def test_normalize_wechat_thread_and_branch(self):
        threads, issues = normalize_window(_window(), _thread_payload(), _meta_wechat())
        self.assertEqual(issues, [])
        self.assertEqual(len(threads), 1)
        t = threads[0]
        self.assertEqual(t["source_type"], "wechat_direct")
        self.assertEqual(t["participants"], ["self", "wx_friend"])
        self.assertEqual(len(t["assertions"]), 1)
        a = t["assertions"][0]
        self.assertEqual(a["epistemic"], "self_stated")
        by_ref = {e["source_ref"]: e for e in t["evidence"]}
        self.assertEqual(a["evidence_ids"], [by_ref["wechat:1"]["id"]])
        self.assertEqual(t["branches"][0]["owner"], "other")
        self.assertEqual(t["branches"][0]["evidence_ids"], [by_ref["wechat:2"]["id"]])
        self.assertEqual(by_ref["wechat:1"]["speaker"], "self")
        md = thread_to_markdown(t)
        self.assertTrue(md.startswith("---\n"))
        self.assertIn("```json", md)

    def test_invalid_quote_is_rejected_not_silently_accepted(self):
        payload = _thread_payload()
        payload["threads"][0]["assertions"][0]["evidence"][0]["quote"] = "我不喜欢徒步"
        threads, issues = normalize_window(_window(), payload, _meta_wechat())
        self.assertEqual(threads, [])
        self.assertTrue(any("quote" in i for i in issues))

    def test_ai_assistant_is_reference_not_evidence(self):
        meta = {
            "m0": {"ref": "brain:conv#0", "who": "me", "speaker": "self", "time": "2026-01-01T10:00:00+08:00",
                   "text": "那这一部分我需要补哪些知识？"},
            "m1": {"ref": "brain:conv#1", "who": "assistant", "speaker": "other_human", "time": "2026-01-01T10:01:00+08:00",
                   "text": "你需要补商业、数据和协作三类知识。"},
        }
        w = _window("ai_chat")
        w.update({"conv_id": "conv", "chat": "DeepSeek"})
        payload = {"threads": [{
            "title": "知识补足", "thread_kind": "thought", "topics": ["成长"], "projects": [],
            "confidence": "medium", "spans": [{"start": "m0", "end": "m1"}], "branches": [],
            "assertions": [{
                "assertion_type": "question", "text": "我沿着助手给的前提追问要补哪些知识。",
                "epistemic": "implicit_adopted", "adoption_level": "context",
                "adoption_signals": ["continuation:那这一部分", "deepening:补哪些知识"],
                "status": "current", "event_time": None, "valid_from": "2026-01-01", "valid_to": None,
                "as_of": "2026-01-01", "stability": "contextual", "confidence": "medium",
                "topics": ["成长"], "evidence": [{"m": "m0", "quote": "那这一部分我需要补哪些知识"}],
                "informed_by": ["m1"], "notes": "",
            }],
        }]}
        threads, issues = normalize_window(w, payload, meta)
        self.assertEqual(issues, [])
        t = threads[0]
        self.assertEqual(t["participants"], ["self"])
        self.assertEqual(t["time_confidence"], "inferred")
        self.assertEqual(t["assertions"][0]["informed_by"], [t["reference_passages"][0]["id"]])
        self.assertEqual(t["reference_passages"][0]["source_kind"], "assistant")
        # assistant 不能作为 evidence
        payload["threads"][0]["assertions"][0]["evidence"] = [{"m": "m1", "quote": "你需要补商业"}]
        threads, issues = normalize_window(w, payload, meta)
        self.assertEqual(threads, [])
        self.assertTrue(any("assistant" in i for i in issues))


if __name__ == "__main__":
    unittest.main()
