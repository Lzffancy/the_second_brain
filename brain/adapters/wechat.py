"""微信聊天记录（WeChat 4.x / xwechat_files）。

流程：定位数据目录 → 复用本机 wx_key 从运行中的微信进程取数据库密钥 → 纯 Python 解密 SQLCipher 页
→ 从消息库中按联系人归并文本消息。
限制：只取文本类消息；图片/语音/文件只保留可读的占位描述；取不到密钥时跳过并提示。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Iterator

from ..models import Conversation, Message
from .base import Adapter

try:
    from Crypto.Cipher import AES  # pycryptodome，本机已装
except ImportError:  # pragma: no cover
    AES = None  # type: ignore

PAGE_SIZE = 4096
# SQLCipher 4 常见保留区布局：(reserve, 布局)
_LAYOUTS = [(48, "iv_first"), (48, "iv_last"), (80, "iv_first"), (80, "iv_last")]


def _key_bytes(obj) -> bytes | None:
    """从 wx_key 返回值里抠出 32 字节原始密钥。"""
    if obj is None:
        return None
    if isinstance(obj, (bytes, bytearray)):
        raw = bytes(obj)
        return raw if len(raw) == 32 else None
    if isinstance(obj, dict):
        for v in obj.values():
            k = _key_bytes(v)
            if k:
                return k
        return None
    if isinstance(obj, str):
        s = obj.strip()
        if len(s) == 64:
            try:
                return bytes.fromhex(s)
            except ValueError:
                pass
        try:
            return _key_bytes(json.loads(s))
        except Exception:
            return None
    return None


def decrypt_sqlcipher(src: Path, dst: Path, key: bytes, page_size: int = PAGE_SIZE) -> bool:
    """解密 SQLCipher 4 数据库文件。用首块明文头 'SQLite format 3\\0' 自校验，失败返回 False。"""
    if AES is None or len(key) != 32:
        return False
    blob = src.read_bytes()
    if len(blob) < page_size:
        return False
    pages = len(blob) // page_size

    def decrypt_with(reserve: int, layout: str) -> bytes | None:
        def iv_of(page: bytes) -> bytes:
            if layout == "iv_first":
                return page[page_size - reserve: page_size - reserve + 16]
            return page[page_size - 16: page_size]

        first = blob[:page_size]
        ct = first[16: page_size - reserve]
        try:
            plain = AES.new(key, AES.MODE_CBC, iv_of(first)).decrypt(ct)
        except Exception:
            return None
        if not plain.startswith(b"SQLite format 3\x00"):
            return None
        out = bytearray(first[:16] + plain)
        for i in range(1, pages):
            page = blob[i * page_size:(i + 1) * page_size]
            ct = page[: page_size - reserve]
            try:
                p = AES.new(key, AES.MODE_CBC, iv_of(page)).decrypt(ct)
            except Exception:
                return None
            out += p
        return bytes(out) + blob[pages * page_size:]

    for reserve, layout in _LAYOUTS:
        data = decrypt_with(reserve, layout)
        if data is not None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            return True
    return False


def find_data_dir(config) -> Path | None:
    configured = (config.adapter("wechat").get("data_dir") or "").strip()
    candidates = []
    if configured:
        candidates.append(Path(configured))
    for p in ("E:/xwechat_files", "D:/xwechat_files", "C:/xwechat_files",
              str(Path.home() / "Documents/xwechat_files"), str(Path.home() / "xwechat_files")):
        candidates.append(Path(p))
    for c in candidates:
        if c.exists() and any(c.glob("*/db_storage/message/message_*.db")):
            return c
    return None


def _msg_dbs(data_dir: Path) -> list[Path]:
    dbs = []
    for wxdir in sorted(data_dir.iterdir()):
        msg_dir = wxdir / "db_storage" / "message"
        if not msg_dir.is_dir():
            continue
        orig = sorted(msg_dir.glob("message_*.db"))
        orig = [p for p in orig if p.name.split("_")[1].split(".")[0].isdigit()]
        dbs.extend(orig)
    return dbs


def decrypt_cache_dir(config) -> Path:
    p = config.data_dir / "wechat" / "decrypted"
    p.mkdir(parents=True, exist_ok=True)
    return p


def obtain_key(config, data_dir: Path) -> bytes | None:
    """先读缓存；没有则复用 wx_key 从运行中的微信进程取。"""
    key_file = config.data_dir / "wechat" / "key.json"
    if key_file.exists():
        try:
            k = bytes.fromhex(json.loads(key_file.read_text(encoding="utf-8")).get("key", ""))
            if len(k) == 32:
                return k
        except Exception:
            pass
    try:
        import wx_key  # type: ignore
        import psutil
    except ImportError:
        return None
    pid = None
    for proc in psutil.process_iter(["pid", "name"]):
        name = (proc.info.get("name") or "").lower()
        if name in ("weixin.exe", "wechat.exe"):
            pid = proc.info["pid"]
            break
    if not pid:
        return None
    try:
        if not wx_key.initialize_hook(int(pid)):
            return None
        deadline = time.time() + 20
        key = None
        while time.time() < deadline and key is None:
            key = _key_bytes(wx_key.poll_key_data())
            if key is None:
                time.sleep(0.5)
        if key:
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.write_text(json.dumps({"key": key.hex()}), encoding="utf-8")
        return key
    except Exception:
        return None
    finally:
        try:
            wx_key.cleanup_hook()
        except Exception:
            pass


_COL_PATTERNS = {
    "content": ("strcontent", "content", "msgcontent", "msg", "message", "body"),
    "talker": ("strtalker", "talker", "username", "sessionid", "session_id", "conversation_id", "chat"),
    "time": ("createtime", "create_time", "timestamp", "time", "msgtime"),
    "type": ("type", "msgtype", "msg_type"),
    "sender": ("issender", "is_sender", "sender", "from_user", "fromuser"),
}


def _pick_columns(cols: list[str]) -> dict[str, str]:
    low = {c.lower(): c for c in cols}
    picked: dict[str, str] = {}
    for role, names in _COL_PATTERNS.items():
        for n in names:
            if n in low:
                picked[role] = low[n]
                break
    return picked


def _extract_table_rows(db_path: Path) -> tuple[str, list[str], list[tuple]]:
    """在解密后的库里找到最像消息表的表，返回 (表名, 列, 行)。"""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        best = None
        for t in tables:
            try:
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')]
                n = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error:
                continue
            picked = _pick_columns(cols)
            if "content" in picked and "talker" in picked and "time" in picked:
                score = n + (100000 if "type" in picked else 0)
                if best is None or score > best[0]:
                    best = (score, t, cols, picked)
        if not best:
            return "", [], []
        _, t, cols, picked = best
        sel = ", ".join(f'"{picked[k]}"' if k in picked else "NULL" for k in ("content", "talker", "time", "type", "sender"))
        rows = conn.execute(f'SELECT {sel} FROM "{t}"').fetchall()
        return t, cols, rows
    finally:
        conn.close()


def _fmt_ts(v) -> str:
    try:
        n = float(v)
        if n > 10**12:
            n /= 1000
        return datetime.fromtimestamp(n).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


class WechatAdapter(Adapter):
    name = "wechat"

    def collect(self) -> Iterator[Conversation]:
        cfg = self.config.adapter("wechat")
        data_dir = find_data_dir(self.config)
        if not data_dir:
            self.warn("未发现微信数据目录（xwechat_files），跳过")
            return
        dbs = _msg_dbs(data_dir)
        if not dbs:
            self.warn(f"微信数据目录下没有消息库：{data_dir}")
            return
        key = obtain_key(self.config, data_dir)
        if not key:
            self.warn("未取到微信数据库密钥：需微信正在运行（复用 wx_key）。首次请打开微信后重新运行 collect")
            return

        cache_dir = decrypt_cache_dir(self.config)
        max_chats = int(cfg.get("max_chats", 300))
        limit_recent = int(cfg.get("limit_recent", 300))
        chats: dict[str, list[Message]] = {}
        extracted_any = False

        for db in dbs:
            rel = db.relative_to(data_dir).as_posix()
            st = db.stat()
            fp = f"{st.st_mtime_ns}:{st.st_size}"
            if self.store.state_get("wechat_db", rel) == fp:
                continue
            dst = cache_dir / f"{db.parent.parent.parent.name}__{db.name}"
            ok = decrypt_sqlcipher(db, dst, key)
            if not ok:
                self.warn(f"解密失败：{db.name}（密钥或版本不匹配）")
                continue
            table, cols, rows = _extract_table_rows(dst)
            if not table:
                self.warn(f"{db.name} 解密成功但未识别出消息表（列：{cols[:12]}），已跳过")
                self.store.state_set("wechat_db", rel, fp)
                continue
            extracted_any = True
            for content, talker, ts, mtype, sender in rows:
                if not talker or not content:
                    continue
                text = str(content).strip()
                if not text or text.startswith(("<msg", "<?xml")):
                    continue
                try:
                    t = int(mtype) if mtype is not None else 1
                except Exception:
                    t = 1
                if t != 1 and not (t == 49 and "\n" in text and "<" not in text):
                    # 非文本消息：图片/语音/文件/系统等给占位
                    text = {3: "[图片]", 34: "[语音]", 43: "[视频]", 47: "[表情]", 49: "[卡片消息]"}.get(t, f"[消息类型{t}]")
                role = "user" if sender in (1, "1", True, "true") else "contact"
                chats.setdefault(str(talker), []).append(
                    Message(role=role, content=text, created_at=_fmt_ts(ts)))
            self.store.state_set("wechat_db", rel, fp)

        if not extracted_any:
            return

        # 按联系人归并：取每个会话最近 limit_recent 条
        for talker, msgs in list(chats.items())[:max_chats]:
            recent = msgs[-limit_recent:]
            first_ts = recent[0].created_at
            last_ts = recent[-1].created_at
            yield Conversation(
                source="wechat", platform="微信", source_id=talker, title=f"微信：{talker}",
                started_at=first_ts, updated_at=last_ts, url=f"weixin://chat/{talker}",
                messages=recent, raw={"talker": talker},
            )
