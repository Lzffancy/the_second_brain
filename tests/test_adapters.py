"""适配器自测：codex / generic(workbuddy) / inbox / local_files，全部用临时样本。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from brain.adapters.claude_code import ClaudeCodeAdapter
from brain.adapters.codex import CodexAdapter
from brain.adapters.generic_chat import parse_generic_chat
from brain.adapters.inbox import InboxAdapter
from brain.adapters.local_files import LocalFilesAdapter
from brain.adapters.workbuddy import WorkBuddyAdapter
from brain.db import Store
from brain.models import Conversation, FileRef, Note
from brain.pipeline import Pipeline
from tests.test_core import make_config


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = make_config(self.root)
        self.store = Store(self.config.db_path)
        self.pipe = Pipeline(self.config, self.store)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_codex_jsonl(self):
        d = self.root / "codex" / "2026" / "12" / "01"
        d.mkdir(parents=True)
        lines = [
            {"timestamp": "2026-12-01T10:00:00Z", "type": "session_meta", "payload": {"id": "sess-1", "timestamp": "2026-12-01T10:00:00Z"}},
            {"timestamp": "2026-12-01T10:00:01Z", "type": "response_item", "payload": {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "<environment_context>\n<cwd>C:/x</cwd>\n</environment_context>"},
                         {"type": "input_text", "text": "帮我整理一下个人知识库的思路"}]}},
            {"timestamp": "2026-12-01T10:00:02Z", "type": "response_item", "payload": {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "从采集层开始，统一 schema。"}]}},
            {"timestamp": "2026-12-01T10:00:03Z", "type": "event_msg", "payload": {"type": "task_complete"}},
        ]
        (d / "rollout-1.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
        self.config.raw["adapters"]["codex"] = {"enabled": True, "path": str(self.root / "codex")}
        convs = list(CodexAdapter(self.config, self.store).collect())
        self.assertEqual(len(convs), 1)
        self.assertEqual(convs[0].source_id, "sess-1")
        self.assertEqual([m.role for m in convs[0].messages], ["user", "assistant"])
        self.assertEqual(convs[0].messages[0].content, "帮我整理一下个人知识库的思路")

    def test_claude_code_jsonl(self):
        d = self.root / "claude" / "proj"
        d.mkdir(parents=True)
        lines = [
            {"type": "summary", "summary": "会话摘要：架构讨论"},
            {"type": "user", "sessionId": "cc-1", "timestamp": "2026-12-01T10:00:00Z", "cwd": "C:/x",
             "uuid": "u1", "message": {"role": "user", "content": "帮我看下这个项目的目录结构"}},
            {"type": "assistant", "sessionId": "cc-1", "timestamp": "2026-12-01T10:00:03Z",
             "uuid": "a1", "message": {"role": "assistant", "content": [{"type": "text", "text": "目录分三层……"}]}},
            {"type": "user", "sessionId": "cc-1", "timestamp": "2026-12-01T10:00:04Z", "uuid": "u2",
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "忽略工具输出"}]}},
        ]
        (d / "cc-1.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
        self.config.raw["adapters"]["claude_code"] = {"enabled": True, "path": str(self.root / "claude")}
        convs = list(ClaudeCodeAdapter(self.config, self.store).collect())
        self.assertEqual(len(convs), 1)
        self.assertEqual(convs[0].title, "会话摘要：架构讨论")
        self.assertEqual([m.role for m in convs[0].messages], ["user", "assistant"])

    def test_generic_chat_filters_noise_and_needs_real_user(self):
        p = self.root / "wb" / "s1.jsonl"
        p.parent.mkdir(parents=True)
        recs = [
            {"type": "user", "message": {"role": "user", "content": "我想把 AI 对话都收集起来，做成个人知识库"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "可以先做统一数据模型"}]}},
            {"type": "user", "message": {"role": "user", "content": "<task-notification><task-id>x</task-id></task-notification>"}},
            {"type": "user", "message": {"role": "user", "content": "<conversation_history_summary>旧摘要</conversation_history_summary>\n你继续帮我完善方案"}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "工具结果不算用户的话"}]}},
            # 上下文压缩残留：/compact、续跑提示、压缩摘要块，都不是用户说的话
            {"type": "user", "message": {"role": "user", "content": "/compact"}},
            {"type": "user", "message": {"role": "user", "content": "Please continue based on the summarized context above. Your original task was: \"整理论文\""}},
            {"type": "user", "message": {"role": "user", "content": "Summary:\n\n1. **Primary Request and Intent:**\n   The user is working on a report."}},
        ]
        p.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in recs), encoding="utf-8")
        conv = parse_generic_chat(p, "workbuddy", "WorkBuddy")
        self.assertIsNotNone(conv)
        self.assertEqual(conv.title, "我想把 AI 对话都收集起来，做成个人知识库")
        self.assertEqual([m.role for m in conv.messages], ["user", "assistant", "user"])
        self.assertTrue(conv.messages[2].content.startswith("你继续帮我完善方案"))
        # 纯工具/通知日志不应生成对话
        p2 = self.root / "wb" / "s2.jsonl"
        p2.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in recs[2:3] + recs[4:5]), encoding="utf-8")
        self.assertIsNone(parse_generic_chat(p2, "workbuddy", "WorkBuddy"))

    def test_workbuddy_adapter_walks_dir(self):
        d = self.root / "wb_proj"
        d.mkdir()
        (d / "chat-1.json").write_text(json.dumps({
            "title": "选题讨论",
            "messages": [{"role": "user", "content": "论文选题结合客服 badcase"},
                         {"role": "assistant", "content": "可以从质检指标切入"}],
        }, ensure_ascii=False), encoding="utf-8")
        self.config.raw["adapters"]["workbuddy"] = {"enabled": True, "path": str(d)}
        convs = list(WorkBuddyAdapter(self.config, self.store).collect())
        self.assertEqual(len(convs), 1)
        self.assertEqual(convs[0].title, "选题讨论")

    def test_inbox_and_local_files(self):
        inbox = self.config.inbox_dir
        (inbox / "note1.md").write_text("---\ntitle: 手机随记\ntags: 灵感, 产品\n---\n\n# 旧标题\n\n把语音笔记也接进来。", encoding="utf-8")
        notes = list(InboxAdapter(self.config, self.store).collect())
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].title, "手机随记")
        self.assertEqual(notes[0].tags, ["灵感", "产品"])
        self.assertTrue(notes[0].created_at.startswith("20"))

        root = self.root / "docs"
        root.mkdir()
        (root / "周报.md").write_text("# 本周\n\n完成了个人知识库的采集层设计。", encoding="utf-8")
        (root / "skip.xyz").write_text("should be ignored", encoding="utf-8")
        sub = root / "node_modules"
        sub.mkdir()
        (sub / "a.md").write_text("ignored dir", encoding="utf-8")
        self.config.raw["files"] = {"roots": [str(root)], "doc_extensions": ["md", "txt"], "media_extensions": [],
                                    "exclude_dirs": ["node_modules"], "exclude_names": [], "max_size_mb": 10, "max_files": 100}
        files = list(LocalFilesAdapter(self.config, self.store).collect())
        self.assertEqual([f.name for f in files], ["周报.md"])
        self.assertIn("采集层设计", files[0].summary)
        self.assertTrue(files[0].sha256)
        # 第二次运行：未变化文件被状态跳过
        self.assertEqual(len(list(LocalFilesAdapter(self.config, self.store).collect())), 0)


if __name__ == "__main__":
    unittest.main()
