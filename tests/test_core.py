"""核心链路自测：归一化 → 存储 → Markdown → 检索 → 回顾/导出。全部在临时目录，不碰真实数据。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from brain.config import Config
from brain.db import Store
from brain.models import Conversation, FileRef, Message, Note
from brain.pipeline import Pipeline
from brain.review import build_review
from brain.search import export_context, search


def make_config(root: Path, **overrides) -> Config:
    raw = {
        "project": {"data_dir": "data", "vault_dir": "vault", "inbox_dir": "inbox"},
        "files": {"roots": [], "doc_extensions": ["md", "txt"], "media_extensions": [], "exclude_dirs": [], "exclude_names": []},
        "adapters": {"codex": {"enabled": False}, "claude_code": {"enabled": False}, "workbuddy": {"enabled": False},
                     "inbox": {"enabled": False}, "local_files": {"enabled": False}, "webingest": {"enabled": False},
                     "wechat": {"enabled": False}},
        "browser": {}, "search": {"limit": 10}, "review": {"days": 7},
    }
    raw.update(overrides)
    return Config(raw, root)


class CorePipelineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = make_config(self.root)
        self.store = Store(self.config.db_path)
        self.pipe = Pipeline(self.config, self.store)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def _conv(self, cid="c1", text="我想做一个个人知识库，把散落在各处的对话收集起来", **kw):
        return Conversation(
            source="codex", platform="Codex", source_id=cid, title=kw.get("title", "知识库想法"),
            started_at="2026-12-01T10:00:00+08:00", updated_at="2026-12-01T10:05:00+08:00",
            url="codex://session/" + cid,
            messages=[Message(role="user", content=text), Message(role="assistant", content="先定统一数据模型，再做适配器和检索。")],
        )

    def test_conversation_roundtrip_and_markdown(self):
        conv = self._conv()
        self.assertTrue(self.pipe.handle_conversation(conv))
        self.assertEqual(self.store.stats()["conversations"], 1)
        md = self.config.vault_dir / conv.id.replace(":", "-")
        rel = self.store.get_markdown_path("conversation", conv.id)
        self.assertTrue(rel and (self.config.vault_dir / rel).exists())
        content = (self.config.vault_dir / rel).read_text(encoding="utf-8")
        self.assertIn("source: \"codex\"", content)
        self.assertIn("## 用户", content)
        self.assertIn("先定统一数据模型", content)
        # raw 归档存在且只写一次
        raw = (self.config.raw_dir / "codex.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(raw), 1)
        self.pipe.handle_conversation(conv)
        raw = (self.config.raw_dir / "codex.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(raw), 1)

    def test_search_long_and_short_query(self):
        self.pipe.handle_conversation(self._conv())
        hits = search(self.store, "个人知识库")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["type"], "conversation")
        self.assertIn("个人知识库", hits[0]["snippet"])
        self.assertTrue(hits[0]["markdown"].startswith("AI对话/"))
        # 2 字短词走 LIKE 兜底
        hits = search(self.store, "知识")
        self.assertEqual(len(hits), 1)
        # trigram 短语：跨消息去重
        hits = search(self.store, "统一数据模型")
        self.assertEqual(len(hits), 1)

    def test_note_file_and_export(self):
        self.pipe.handle_note(Note(source="inbox", platform="手动投递", source_id="a.md", title="手机笔记：选题",
                                   content="论文选题想结合客服资源与 badcase 检出。", created_at="2026-12-02T09:00:00+08:00"))
        f = FileRef(source="local_files", platform="本地文件", source_id="p1", path=r"C:\tmp\开题报告.docx",
                    name="开题报告.docx", ext="docx", size=1234, mtime="2026-12-03T09:00:00+08:00",
                    sha256="abc", summary="T公司智能客服大模型对话质量检测", text="第三章 论文选题与研究方法。")
        self.assertTrue(self.pipe.handle_file(f))
        self.assertEqual(search(self.store, "客服资源", entity_type="note")[0]["title"], "手机笔记：选题")
        self.assertEqual(search(self.store, "研究方法", entity_type="file")[0]["path"], r"C:\tmp\开题报告.docx")
        md = export_context(self.store, "选题", limit=5)
        self.assertIn("个人知识库上下文：选题", md)
        self.assertIn("开题报告.docx", md)
        fname, report = build_review(self.store, days=3650)
        self.assertTrue(fname.startswith("review-") and fname.endswith(".md"))
        self.assertIn("手机笔记：选题", report)

    def test_search_filter_and_delete_source(self):
        self.pipe.handle_conversation(self._conv("c1", text="alpha 知识库想法"))
        self.pipe.handle_conversation(self._conv("c2", text="beta 知识库想法"))
        self.assertEqual(len(search(self.store, "知识库")), 2)
        self.assertEqual(len(search(self.store, "知识库", source="codex")), 2)
        self.assertEqual(len(search(self.store, "知识库", source="web.deepseek")), 0)
        res = self.store.delete_source("codex")
        self.assertEqual(res["conversations"], 2)
        self.assertEqual(search(self.store, "知识库"), [])
        # 删除后可以重新写入
        self.pipe.handle_conversation(self._conv("c3", text="重新采集 知识库"))
        self.assertEqual(len(search(self.store, "知识库")), 1)


if __name__ == "__main__":
    unittest.main()
