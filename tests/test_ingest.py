"""Agent 交接入库自测：JSONL 协议、校验、角色映射、幂等覆盖、坏行跳过。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from brain.adapters.webingest import WebIngestAdapter, record_to_conversation
from brain.db import Store
from brain.pipeline import Pipeline
from brain.search import search
from tests.test_core import make_config


class IngestTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = make_config(self.root)
        self.store = Store(self.config.db_path)
        self.pipe = Pipeline(self.config, self.store)
        self.web = self.config.inbox_dir / "web"
        self.web.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def _rec(self, **kw):
        rec = {
            "schema": "sb.conversation.v1", "source": "deepseek", "source_id": "9ab3cb50-0000-4000-8000-00000000abcd",
            "title": "职业规划讨论", "url": "https://chat.deepseek.com/a/chat/s/9ab3cb50-0000-4000-8000-00000000abcd",
            "collected_at": "2026-12-21T09:00:00+08:00", "collected_by": "agent",
            "messages": [
                {"role": "user", "content": "中间层的能力是不是在变平？"},
                {"role": "assistant", "content": "可以把中间层理解为标准化执行与协调层。"},
            ],
        }
        rec.update(kw)
        return rec

    def test_jsonl_roundtrip_dedupe_and_update(self):
        f = self.web / "deepseek-20261221.jsonl"
        bad = {"source": "gemini", "messages": []}
        f.write_text(json.dumps(self._rec(), ensure_ascii=False) + "\n" + json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        adapter = WebIngestAdapter(self.config, self.store)
        convs = list(adapter.collect())
        self.assertEqual(len(convs), 1)
        self.assertEqual(len(adapter.warnings), 1)
        self.assertIn("messages", adapter.warnings[0])
        self.pipe.handle_conversation(convs[0])

        hits = search(self.store, "中间层")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "web.deepseek:9ab3cb50-0000-4000-8000-00000000abcd")
        self.assertEqual(hits[0]["platform"], "DeepSeek")
        self.assertEqual(hits[0]["title"], "职业规划讨论")

        # 文件未变：增量状态跳过
        self.assertEqual(len(list(WebIngestAdapter(self.config, self.store).collect())), 0)

        # 文件更新（追加了一轮）：同 id 覆盖，不产生重复对话
        rec = self._rec()
        rec["messages"].append({"role": "user", "content": "补充：还有哪些岗位适合？"})
        f.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        convs = list(WebIngestAdapter(self.config, self.store).collect())
        self.assertEqual(len(convs), 1)
        self.pipe.handle_conversation(convs[0])
        self.assertEqual(self.store.stats()["conversations"], 1)
        self.assertEqual(len(search(self.store, "还有哪些岗位")), 1)

    def test_source_id_derivation_and_role_mapping(self):
        # 没有 source_id 时从 url 末段推导；role 别名归一
        rec = self._rec(source="chatgpt", source_id="", url="https://chatgpt.com/c/68f0a1b2-c3d4-4e5f-8a9b-0c1d2e3f4a5b",
                        messages=[{"role": "human", "content": "先做哪个模块"}, {"role": "ai", "content": "先做入库"},
                                  {"role": "narrator", "content": "页面备注"}])
        conv, err = record_to_conversation(rec)
        self.assertEqual(err, "")
        self.assertEqual(conv.id, "web.chatgpt:68f0a1b2-c3d4-4e5f-8a9b-0c1d2e3f4a5b")
        self.assertEqual([m.role for m in conv.messages], ["user", "assistant", "unknown"])
        self.assertEqual(conv.platform, "ChatGPT")

    def test_validation_errors_are_explicit(self):
        self.assertIn("source", record_to_conversation({"messages": [{"role": "user", "content": "x"}]})[1])
        self.assertIn("messages", record_to_conversation({"source": "deepseek", "messages": []})[1])
        self.assertIn("content", record_to_conversation({"source": "deepseek", "messages": [{"role": "user", "content": "  "}]})[1])
        self.assertIn("role", record_to_conversation({"source": "deepseek", "messages": [{"role": "narrator", "content": "只有旁白"}]})[1])
        self.assertIn("JSON", record_to_conversation("not a dict")[1])


if __name__ == "__main__":
    unittest.main()
