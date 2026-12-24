"""WorkBuddy 本地会话：~/.workbuddy/projects/**/*.jsonl 等。

WorkBuddy 各版本会话文件字段不完全固定，这里用通用解析器做容错提取。
若首次运行提取为空，把实际文件路径发给维护者补一个字段映射即可。
"""
from __future__ import annotations

import glob
from pathlib import Path
from typing import Iterator

from ..models import Conversation
from .base import Adapter
from .generic_chat import parse_generic_chat


class WorkBuddyAdapter(Adapter):
    name = "workbuddy"

    def collect(self) -> Iterator[Conversation]:
        base = self.config.path(self.config.adapter("workbuddy").get("path", "~/.workbuddy/projects"))
        if not base.exists():
            self.warn(f"WorkBuddy 会话目录不存在：{base}")
            return
        files: list[str] = []
        for pat in ("*.jsonl", "*.json"):
            files.extend(glob.glob(str(base / "**" / pat), recursive=True))
        files = sorted(set(files))
        if not files:
            self.warn(f"未找到 WorkBuddy 会话文件：{base}")
            return
        found = 0
        for fp in files:
            path = Path(fp)
            if path.stat().st_size > 30 * 1024 * 1024:
                continue
            conv = parse_generic_chat(path, "workbuddy", "WorkBuddy")
            if conv:
                found += 1
                yield conv
        if found == 0:
            self.warn(f"发现 {len(files)} 个 WorkBuddy 文件但未识别出对话，可能是新格式")
