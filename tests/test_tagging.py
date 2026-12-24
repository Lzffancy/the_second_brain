"""标注层自测：切段 → 任务包 → 校验导入（含拒绝坏行）→ 报告 → 溯源图谱。全在临时目录。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from brain import tagging
from brain.db import Store
from brain.models import Conversation, Message


class TaggingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "data"
        self.vault_dir = root / "vault"

        class Cfg:
            pass

        self.config = Cfg()
        self.config.data_dir = self.data_dir
        self.config.vault_dir = self.vault_dir
        self.store = Store(self.data_dir / "brain.db")
        conv = Conversation(
            source="web.test", platform="Test", source_id="c1", title="那晚的对话",
            started_at="2026-12-20T10:00:00+08:00",
            messages=[
                Message(role="user", content="我最近总是睡不着，体检报告说指标偏高，要不要去医院看看？", seq=0),
                Message(role="assistant", content="先看体检指标的具体数值，再决定挂哪个科。", seq=1),
                Message(role="user", content="另外我该不该接这个新工作的 offer，薪资高但方向不确定？", seq=2),
                Message(role="assistant", content="先列出你真正在意的东西。", seq=3),
            ],
        )
        self.store.upsert_conversation(conv, raw_ref="data/raw/web.test.jsonl#a", markdown_path="AI对话/web.test/c1.md",
                                       digest="d1")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_build_creates_segments_and_jobs(self):
        res = tagging.build(self.store, self.config)
        self.assertEqual(res["segments"], 2)
        self.assertEqual(res["pending_segments"], 2)
        jobs = list((self.data_dir / "tag" / "jobs").glob("batch-*.json"))
        self.assertEqual(len(jobs), 1)
        packet = json.loads(jobs[0].read_text(encoding="utf-8"))
        segs = packet["conversations"][0]["segments"]
        self.assertEqual([s["seq"] for s in segs], [0, 2])

    def test_import_valid_and_rejects_bad_quote(self):
        tagging.build(self.store, self.config)
        cid = "web.test:c1"
        good = {"seg_id": f"{cid}#0", "noise": False, "domains": ["state"], "intent": "决策",
                "summary": "睡眠与体检", "evidence": [{"seq": 0, "quote": "体检报告说指标偏高"}]}
        bad_quote = {"seg_id": f"{cid}#2", "noise": False, "domains": ["direction"], "intent": "决策",
                     "summary": "职业选择", "evidence": [{"seq": 2, "quote": "这句话原文里没有"}]}
        bad_domain = {"seg_id": f"{cid}#2", "noise": False, "domains": ["nope"], "intent": "决策",
                      "summary": "x", "evidence": [{"seq": 2, "quote": "新工作的 offer"}]}
        path = self.data_dir / "labels.jsonl"
        path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (good, bad_quote, bad_domain)),
                        encoding="utf-8")
        res = tagging.import_labels(self.store, path)
        self.assertEqual(res["accepted"], 1)
        self.assertEqual(res["rejected"], 2)
        rep = tagging.report(self.store)
        self.assertEqual(rep["annotated"], 1)
        self.assertEqual(rep["by_domain"]["state"], 1)

    def test_rule_noise_and_traceable_graph(self):
        conv = Conversation(
            source="web.test", platform="Test", source_id="c2", title="问候",
            started_at="2026-12-20T11:00:00+08:00",
            messages=[Message(role="user", content="你好", seq=0),
                      Message(role="assistant", content="你好！", seq=1)],
        )
        self.store.upsert_conversation(conv, raw_ref="data/raw/web.test.jsonl#b",
                                       markdown_path="AI对话/web.test/c2.md", digest="d2")
        tagging.build(self.store, self.config)
        rep = tagging.report(self.store)
        self.assertEqual(rep["rule_noise"], 1)
        cid = "web.test:c1"
        label = {"seg_id": f"{cid}#0", "noise": False, "domains": ["state"], "intent": "决策",
                 "summary": "睡眠与体检", "evidence": [{"seq": 0, "quote": "体检报告说指标偏高"}]}
        p = self.data_dir / "l2.jsonl"
        p.write_text(json.dumps(label, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(tagging.import_labels(self.store, p)["accepted"], 1)
        res = tagging.export_graph(self.store, self.config)
        graph = json.loads(Path(res["graph"]).read_text(encoding="utf-8"))
        edge = [e for e in graph["edges"] if e["target"] == "domain:state"][0]
        self.assertEqual(edge["evidence"][0]["quote"], "体检报告说指标偏高")
        self.assertEqual(edge["markdown_path"], "AI对话/web.test/c1.md")
        page = (self.vault_dir / "我" / "我的状态.md").read_text(encoding="utf-8")
        self.assertIn("体检报告说指标偏高", page)
        self.assertIn("../AI对话/web.test/c1.md", page)


if __name__ == "__main__":
    unittest.main()
