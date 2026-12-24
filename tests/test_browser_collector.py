"""浏览器采集器端到端自测：本地模拟站点 → collect.mjs → 校验 JSONL。不碰真实站点、不碰用户配置。"""
from __future__ import annotations

import functools
import http.server
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOCK = ROOT / "tests" / "mock_site"
COLLECTOR = ROOT / "brain" / "browser" / "collect.mjs"


def _find_chrome() -> str | None:
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(p).exists():
            return p
    return None


@unittest.skipUnless(shutil.which("node") and _find_chrome(), "需要 node 与 Chrome/Edge")
class BrowserCollectorTest(unittest.TestCase):
    def test_collect_from_mock_site(self):
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(MOCK))
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        tmp = Path(tempfile.mkdtemp(prefix="brain_browser_test_"))
        try:
            rt = {
                "site": "mock",
                "recipe": {
                    "platform": "MockChat", "url": f"http://127.0.0.1:{port}/index.html",
                    "link_regex": r"chat-([a-z0-9]+)\.html",
                    "user_selectors": [".msg-user"], "assistant_selectors": [".msg-assistant"],
                    "title_selectors": ["h1"], "expand_texts": [], "settle_ms": 300, "scroll_rounds": 1,
                },
                "out": str(tmp / "out.jsonl"), "chrome": _find_chrome(),
                "profile_dir": str(tmp / "profile"), "profile_directory": "", "headless": True,
                "port": 9333, "seen": [], "limit": 5, "timeout_sec": 120, "login_mode": False,
            }
            cfg = tmp / "rt.json"
            cfg.write_text(json.dumps(rt, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(["node", str(COLLECTOR), "--config", str(cfg)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=150)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            summary = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["found"], 2)
            records = [json.loads(x) for x in (tmp / "out.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
            by_id = {r["id"]: r for r in records}
            self.assertIn("a1", by_id)
            a1 = by_id["a1"]
            self.assertEqual(a1["title"], "个人知识库怎么做")
            self.assertEqual([m["role"] for m in a1["messages"]], ["user", "assistant", "user", "assistant"])
            self.assertIn("SQLite", a1["messages"][1]["text"])
            self.assertIn("白云山", by_id["b2"]["messages"][0]["text"])
        finally:
            srv.shutdown()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
