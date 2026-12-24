"""网页版 AI 对话采集：Python 准备参数、解析结果，抓取由 browser/collect.mjs（Node 22 + CDP）完成。

浏览器配置固定用独立配置目录 data/chrome-profile（dedicated）：
- 与用户日常 Chrome 隔离，不会动到真实配置；
- 首次用 `python run.py login <site>` 打开可见窗口登录一次，Cookie 留在独立目录里，后续采集无头复用。
采集器边抓边写临时 JSONL，本适配器每秒读新增行实时入库（中断后再跑会先收编临时文件里的记录）。
教训：不要指向/复制真实 Chrome 配置目录跑无头实例——Chrome 的图像绑定加密会让不可解密的 cookie 被清理。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Iterator

from ..models import Conversation, Message, now_iso
from .base import Adapter

SITES_FILE = Path(__file__).resolve().parent.parent / "browser" / "sites.json"
COLLECTOR = Path(__file__).resolve().parent.parent / "browser" / "collect.mjs"

_CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge",
]


def find_chrome(config) -> str | None:
    configured = (config.browser.get("chrome") or "").strip()
    if configured and Path(configured).exists():
        return configured
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        for p in (Path(local) / "Google/Chrome/Application/chrome.exe",
                  Path(local) / "Microsoft/Edge/Application/msedge.exe"):
            if p.exists():
                return str(p)
    for p in _CHROME_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def node_binary() -> str | None:
    return shutil.which("node")


def load_sites() -> dict:
    data = json.loads(SITES_FILE.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def _clean_site_text(site: str, role: str, text: str) -> str:
    """清掉站点读屏文案带出来的角色前缀与重复片段（如 Gemini 的「你说 X X」「Gemini 说」）。"""
    t = (text or "").strip()
    if site == "gemini":
        label = "你说" if role == "user" else "Gemini 说"
        if t.startswith(label):
            t = t[len(label):].strip()
        parts = [p.strip() for p in re.split(r"\s{2,}|\n+", t) if p.strip()]
        if len(parts) >= 2 and len(set(parts)) == 1:
            t = parts[0]
        elif len(t) >= 2 and len(t) % 2 == 0 and t[: len(t) // 2].strip() == t[len(t) // 2:].strip():
            t = t[: len(t) // 2].strip()
    return t


def _runtime_config(config, site: str, recipe: dict, seen: list[str], limit: int) -> dict:
    b = config.browser
    tmp_dir = config.data_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return {
        "site": site,
        "recipe": recipe,
        "out": str(tmp_dir / f"webchat-{site}.jsonl"),
        "chrome": find_chrome(config),
        "profile_dir": str(config.resolve_profile_dir()),
        "profile_directory": "",
        "headless": bool(b.get("headless", True)),
        "port": int(b.get("debug_port", 9222)),
        "seen": seen,
        "limit": limit,
        "timeout_sec": int(config.adapter("webchat").get("timeout_sec", 900)),
        "login_mode": False,
    }


def _record_to_conv(site: str, platform: str, r: dict) -> Conversation | None:
    msgs: list[Message] = []
    for m in r.get("messages", []):
        role = m.get("role") if m.get("role") in ("user", "assistant") else "unknown"
        content = _clean_site_text(site, role, str(m.get("text") or ""))
        if content:
            msgs.append(Message(role=role, content=content))
    if not msgs:
        return None
    return Conversation(
        source=f"webchat.{site}", platform=platform, source_id=str(r["id"]),
        title=(r.get("title") or r.get("list_title") or str(r["id"]))[:160],
        started_at=r.get("captured_at") or now_iso(), updated_at=r.get("captured_at") or "",
        url=r.get("final_url") or r.get("url") or "", messages=msgs,
        raw={"site": site, "list_title": r.get("list_title", "")},
    )


def _read_records(path: Path) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def _stream_collector(rt: dict, timeout: int, holder: dict) -> Iterator[str]:
    """启动采集器并边跑边读它的输出 JSONL；summary 写进 holder。"""
    tmp = Path(rt["out"]).parent
    tmp.mkdir(parents=True, exist_ok=True)
    cfg_file = tmp / f"runtime-{rt['site']}.json"
    cfg_file.write_text(json.dumps(rt, ensure_ascii=False), encoding="utf-8")
    node = node_binary()
    if not node:
        holder["error"] = "未找到 node（需要 Node 22+）"
        return
    proc = subprocess.Popen([node, str(COLLECTOR), "--config", str(cfg_file)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    out = Path(rt["out"])
    emitted = 0
    deadline = time.time() + timeout + 120
    try:
        while True:
            if out.exists():
                try:
                    lines = out.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = []
                while emitted < len(lines):
                    yield lines[emitted]
                    emitted += 1
            if proc.poll() is not None:
                break
            if time.time() > deadline:
                holder["error"] = "采集超时，进程已终止"
                proc.kill()
                break
            time.sleep(1.0)
        lines = _read_lines(out)
        while emitted < len(lines):
            yield lines[emitted]
            emitted += 1
    finally:
        try:
            stdout, stderr = proc.communicate(timeout=20)
        except Exception:
            proc.kill()
            stdout, stderr = "", ""
        summary: dict = {}
        for line in reversed((stdout or "").strip().splitlines()):
            try:
                summary = json.loads(line)
                break
            except Exception:
                continue
        if not summary:
            summary = {"ok": proc.returncode == 0, "error": (stderr or "").strip()[:300]}
        holder["summary"] = summary


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    except OSError:
        return []


def _run_collector(rt: dict, timeout: int) -> tuple[dict, str]:
    """阻塞式运行（login 用）。"""
    tmp = Path(rt["out"]).parent
    tmp.mkdir(parents=True, exist_ok=True)
    cfg_file = tmp / f"runtime-{rt['site']}.json"
    cfg_file.write_text(json.dumps(rt, ensure_ascii=False), encoding="utf-8")
    node = node_binary()
    if not node:
        return {"ok": False, "error": "未找到 node（需要 Node 22+）"}, ""
    proc = subprocess.run([node, str(COLLECTOR), "--config", str(cfg_file)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout + 180)
    summary: dict = {"ok": False, "error": f"采集器退出码 {proc.returncode}"}
    for line in reversed((proc.stdout or "").strip().splitlines()):
        try:
            summary = json.loads(line)
            break
        except Exception:
            continue
    if not summary.get("ok") and not summary.get("error"):
        summary["error"] = (proc.stderr or "").strip()[:400]
    return summary, proc.stderr or ""


class WebChatAdapter(Adapter):
    name = "webchat"

    def collect(self) -> Iterator[Conversation]:
        cfg = self.config.adapter("webchat")
        sites = cfg.get("sites") or []
        if not sites:
            self.warn("未配置 webchat.sites")
            return
        if not find_chrome(self.config):
            self.warn("未找到 Chrome/Edge，跳过网页采集")
            return
        if not node_binary():
            self.warn("未找到 node（需要 Node 22+），跳过网页采集")
            return
        recipes = load_sites()
        limit = int(cfg.get("limit_per_site", 20))
        for site in sites:
            recipe = recipes.get(site)
            if not recipe:
                self.warn(f"未知站点 {site}（见 brain/browser/sites.json）")
                continue
            source = f"webchat.{site}"
            platform = recipe.get("platform", site)
            rows = self.store.conn.execute("SELECT id FROM conversations WHERE source=?", (source,)).fetchall()
            seen = {r["id"].split(":", 1)[1] for r in rows}
            refresh: set[str] = set()
            if cfg.get("refresh_unknown"):
                bad = self.store.conn.execute(
                    "SELECT DISTINCT v.id FROM conversations v JOIN messages m ON m.conversation_id = v.id "
                    "WHERE v.source = ? AND m.role = 'unknown'", (source,)).fetchall()
                refresh = {r["id"].split(":", 1)[1] for r in bad}
            out = Path(_runtime_config(self.config, site, recipe, [], limit)["out"])
            count = 0

            # 1) 先收编上次中断遗留的临时文件，立刻入库
            if out.exists():
                for rec in _read_records(out):
                    cid = str(rec.get("id") or "")
                    if not cid or (cid in seen and cid not in refresh):
                        continue
                    conv = _record_to_conv(site, platform, rec)
                    if conv:
                        seen.add(cid)
                        count += 1
                        yield conv
                try:
                    out.unlink()
                except OSError:
                    pass
                if count:
                    print(f"[webchat] {site}: 从上次中断的缓存收编 {count} 条", flush=True)

            # 2) 继续采新的（已入库 id 跳过；refresh_unknown 时强制重采 unknown 的），边采边入库
            rt = _runtime_config(self.config, site, recipe, sorted(seen), max(limit, len(refresh)))
            rt["refresh_ids"] = sorted(refresh)
            if refresh:
                print(f"[webchat] {site}: 重采 {len(refresh)} 条 role=unknown 的对话", flush=True)
            holder: dict = {}
            for line in _stream_collector(rt, rt["timeout_sec"], holder):
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                cid = str(rec.get("id") or "")
                if not cid or (cid in seen and cid not in refresh):
                    continue
                conv = _record_to_conv(site, platform, rec)
                if not conv:
                    continue
                seen.add(cid)
                count += 1
                if count % 10 == 0:
                    print(f"[webchat] {site}: 已采集 {count} 条…（{conv.title[:24]}）", flush=True)
                yield conv

            summary = holder.get("summary") or {}
            if holder.get("error"):
                self.warn(f"{site}: {holder['error']}")
            elif not summary.get("ok"):
                hint = "（需要登录：运行 python run.py login %s）" % site if summary.get("login_suspected") else ""
                self.warn(f"{site}: {summary.get('error') or '采集失败'}{hint}")
            else:
                if summary.get("login_suspected"):
                    self.warn(f"{site}: 页面疑似登录页，运行 python run.py login {site} 登录后再采")
                if summary.get("truncated"):
                    self.warn(f"{site}: 达到单次上限 {limit} 条，本轮采集 {summary.get('collected')} 条；再次运行 collect 会继续")
            print(f"[webchat] {site}: 本轮共 {count} 条", flush=True)


def login(config, site: str) -> int:
    """打开可见浏览器到站点页并保持不关，等用户登录完再关闭窗口。登录态写入独立配置目录。"""
    recipes = load_sites()
    recipe = recipes.get(site)
    if not recipe:
        print(f"未知站点 {site}；可选：{', '.join(recipes)}")
        return 1
    if not find_chrome(config):
        print("未找到 Chrome/Edge")
        return 1
    if not node_binary():
        print("未找到 node")
        return 1
    rt = _runtime_config(config, site, recipe, [], 0)
    rt["headless"] = False
    rt["login_mode"] = True
    summary, _ = _run_collector(rt, 60)
    if summary.get("ok"):
        print(f"已打开 {recipe.get('platform', site)}（独立登录窗口），请在里面完成登录后关闭该窗口。")
        print("然后运行 python run.py collect --only webchat --site " + site)
        return 0
    print("启动失败：" + str(summary.get("error")))
    return 1
