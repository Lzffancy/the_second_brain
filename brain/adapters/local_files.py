"""本地文件扫描：只登记位置/大小/摘要，正文仅用于检索，不复制原文件。"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Iterator

from ..extract import extract_text
from ..models import FileRef
from ..textutil import extractive_summary, sanitize_text
from .base import Adapter

MEDIA_LABEL = {
    "png": "图片", "jpg": "图片", "jpeg": "图片", "gif": "图片", "webp": "图片", "bmp": "图片",
    "mp4": "视频", "mov": "视频", "avi": "视频", "mkv": "视频", "mp3": "音频", "wav": "音频",
    "zip": "压缩包", "rar": "压缩包", "7z": "压缩包", "exe": "可执行文件", "msi": "安装包", "apk": "安装包",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class LocalFilesAdapter(Adapter):
    name = "local_files"

    def collect(self) -> Iterator[FileRef]:
        cfg = self.config.files
        excludes = set(cfg.get("exclude_dirs", []))
        exclude_names = set(cfg.get("exclude_names", []))
        doc_exts = {str(e).lower().lstrip(".") for e in cfg.get("doc_extensions", [])}
        media_exts = {str(e).lower().lstrip(".") for e in cfg.get("media_extensions", [])}
        max_size = int(cfg.get("max_size_mb", 50)) * 1024 * 1024
        max_files = int(cfg.get("max_files", 20000))
        count = 0
        for root in cfg.get("roots", []):
            root_path = self.config.path(root)
            if not root_path.exists():
                self.warn(f"扫描目录不存在：{root}")
                continue
            for dirpath, dirnames, filenames in os.walk(root_path):
                dirnames[:] = sorted(d for d in dirnames if d not in excludes and not d.startswith("."))
                for fn in sorted(filenames):
                    if fn in exclude_names:
                        continue
                    p = Path(dirpath) / fn
                    ext = p.suffix.lower().lstrip(".")
                    if ext not in doc_exts and ext not in media_exts:
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size == 0 or st.st_size > max_size:
                        continue
                    if count >= max_files:
                        self.warn(f"达到 max_files={max_files} 上限，剩余文件未扫描")
                        return
                    key = str(p)
                    fingerprint = f"{st.st_mtime_ns}:{st.st_size}"
                    if self.store.state_get("local_files", key) == fingerprint:
                        continue
                    count += 1
                    mtime = datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")
                    if ext in doc_exts:
                        text, meta = extract_text(p, max_chars=30000)
                        text = sanitize_text(text)
                        summary = extractive_summary(text, 140)
                        if not summary:
                            note = meta.get("note", "")
                            summary = f"{ext.upper()} 文件，未提取到正文" + (f"（{note}）" if note else "")
                        sha = sha256_file(p)
                    else:
                        text = ""
                        label = MEDIA_LABEL.get(ext, "文件")
                        summary = f"{label}（{ext}），仅登记位置，未提取正文"
                        sha = ""
                    self.store.state_set("local_files", key, fingerprint)
                    yield FileRef(
                        source="local_files", platform="本地文件", source_id=key, path=str(p), name=fn,
                        ext=ext, size=st.st_size, mtime=mtime, sha256=sha, summary=summary, text=text,
                        raw={"dir": str(root_path)},
                    )
