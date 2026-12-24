"""文件文本提取。只用标准库；PDF 若本机装了 pypdf 则自动启用。"""
from __future__ import annotations

import html
import logging
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .textutil import read_text_auto, sanitize_text

logging.getLogger("pypdf").setLevel(logging.CRITICAL)

_PURE_TEXT = {".md", ".txt", ".csv", ".json", ".py", ".js", ".ts", ".java", ".c", ".cpp", ".go",
              ".yaml", ".yml", ".toml", ".tex", ".log", ".sql", ".sh", ".bat", ".ps1"}
_XML_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    # 块级标签换行
    raw = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|br|section|article|title)>", "\n", raw)
    raw = re.sub(r"(?i)<br\s*/?>", "\n", raw)
    raw = re.sub(r"<[^>]+>", " ", raw)
    return html.unescape(raw)


def _xml_texts(data: bytes, tag_suffix: str) -> list[str]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    out: list[str] = []
    for el in root.iter():
        if el.tag.endswith(tag_suffix) and el.text:
            out.append(el.text)
    return out


def _docx_text(path: Path) -> tuple[str, dict]:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml")
    root = ET.fromstring(xml)
    paras: list[str] = []
    for p in root.iter(f"{_XML_NS}p"):
        parts = [t.text or "" for t in p.iter(f"{_XML_NS}t")]
        line = "".join(parts).strip()
        if line:
            paras.append(line)
    return "\n".join(paras), {"paragraphs": len(paras)}


def _xlsx_text(path: Path) -> tuple[str, dict]:
    with zipfile.ZipFile(path) as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = _xml_texts(z.read("xl/sharedStrings.xml"), "}t")
        sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        lines: list[str] = []
        for s in sheets[:10]:
            vals = _xml_texts(z.read(s), "}v")
            for v in vals:
                if v.isdigit() and int(v) < len(shared):
                    lines.append(shared[int(v)])
                elif v.strip():
                    lines.append(v)
        return "\n".join(lines), {"sheets": len(sheets)}


def _pptx_text(path: Path) -> tuple[str, dict]:
    with zipfile.ZipFile(path) as z:
        slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                        key=lambda n: int(re.search(r"(\d+)", n).group(1)))
        chunks: list[str] = []
        for i, s in enumerate(slides[:200], 1):
            texts = [t for t in _xml_texts(z.read(s), "}t") if t.strip()]
            if texts:
                chunks.append(f"[第{i}页] " + " | ".join(texts))
        return "\n".join(chunks), {"slides": len(slides)}


def _pdf_text(path: Path) -> tuple[str, dict]:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        return "", {"note": "未安装 pypdf，PDF 仅登记位置与大小"}
    try:
        reader = PdfReader(str(path))
        pages = []
        for page in reader.pages[:80]:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                pages.append("")
        text = "\n".join(pages).strip()
        meta = {"pages": len(reader.pages)}
        try:
            if reader.metadata and reader.metadata.title:
                meta["title"] = str(reader.metadata.title)
        except Exception:
            pass
        return text, meta
    except Exception as e:  # 加密、损坏
        return "", {"note": f"PDF 解析失败: {type(e).__name__}"}


def extract_text(path: Path, max_chars: int = 60000) -> tuple[str, dict]:
    """返回 (提取的文本, 附加信息)。不支持的类型返回空文本，不抛异常。"""
    try:
        text, meta = _extract_text_inner(path, max_chars)
    except Exception as e:
        return "", {"note": f"提取失败: {type(e).__name__}: {e}"}
    return sanitize_text(text)[:max_chars], meta


def _extract_text_inner(path: Path, max_chars: int) -> tuple[str, dict]:
    ext = path.suffix.lower()
    try:
        if ext in _PURE_TEXT:
            return read_text_auto(path, limit_chars=max_chars), {}
        if ext in {".html", ".htm"}:
            raw = read_text_auto(path, limit_chars=max_chars * 3)
            return _html_to_text(raw)[:max_chars], {}
        if ext == ".docx":
            text, meta = _docx_text(path)
            return text[:max_chars], meta
        if ext == ".xlsx":
            text, meta = _xlsx_text(path)
            return text[:max_chars], meta
        if ext == ".pptx":
            text, meta = _pptx_text(path)
            return text[:max_chars], meta
        if ext == ".pdf":
            text, meta = _pdf_text(path)
            return text[:max_chars], meta
    except Exception as e:
        return "", {"note": f"提取失败: {type(e).__name__}: {e}"}
    return "", {"note": "不提取正文"}
