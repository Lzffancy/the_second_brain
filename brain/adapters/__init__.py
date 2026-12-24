"""适配器注册表。新增来源：写一个继承 Adapter 的类，在这里加一行即可。"""
from .base import Adapter
from .claude_code import ClaudeCodeAdapter
from .codex import CodexAdapter
from .inbox import InboxAdapter
from .local_files import LocalFilesAdapter
from .webchat import WebChatAdapter
from .webingest import WebIngestAdapter
from .wechat import WechatAdapter
from .workbuddy import WorkBuddyAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    "codex": CodexAdapter,
    "claude_code": ClaudeCodeAdapter,
    "workbuddy": WorkBuddyAdapter,
    "inbox": InboxAdapter,
    "webingest": WebIngestAdapter,
    "local_files": LocalFilesAdapter,
    "webchat": WebChatAdapter,
    "wechat": WechatAdapter,
}

__all__ = ["ADAPTERS", "Adapter"]
