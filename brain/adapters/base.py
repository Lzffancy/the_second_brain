"""适配器基类。新增一个来源 = 新建一个文件 + 在 adapters/__init__.py 注册一行。"""
from __future__ import annotations

from typing import Iterator, Union

from ..config import Config
from ..db import Store
from ..models import Conversation, FileRef, Note

Item = Union[Conversation, Note, FileRef]


class Adapter:
    name: str = "base"

    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store
        self.warnings: list[str] = []
        self.items = 0

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def collect(self) -> Iterator[Item]:
        raise NotImplementedError
