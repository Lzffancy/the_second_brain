"""配置加载。配置文件在项目根目录 config.toml，人类可直接编辑。"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Config:
    def __init__(self, raw: dict[str, Any], root: Path = PROJECT_ROOT):
        self.raw = raw
        self.root = root

    @classmethod
    def load(cls, root: Path | Path = PROJECT_ROOT) -> "Config":
        path = Path(root) / "config.toml"
        if not path.exists():
            raise FileNotFoundError(
                "缺少 config.toml：先复制样例再按本机路径修改 -> cp config.example.toml config.toml")
        with open(path, "rb") as f:
            return cls(tomllib.load(f), Path(root))

    # ---- 路径 ----
    def path(self, value: str) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(value)))

    @property
    def data_dir(self) -> Path:
        p = self.root / self.raw["project"]["data_dir"]
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def vault_dir(self) -> Path:
        p = self.root / self.raw["project"]["vault_dir"]
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def inbox_dir(self) -> Path:
        p = self.root / self.raw["project"]["inbox_dir"]
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def raw_dir(self) -> Path:
        p = self.data_dir / "raw"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "brain.db"

    @property
    def reports_dir(self) -> Path:
        p = self.data_dir / "reports"
        p.mkdir(parents=True, exist_ok=True)
        return p

    # ---- 配置段 ----
    @property
    def files(self) -> dict[str, Any]:
        return self.raw.get("files", {})

    @property
    def search_limit(self) -> int:
        return int(self.raw.get("search", {}).get("limit", 10))

    @property
    def review_days(self) -> int:
        return int(self.raw.get("review", {}).get("days", 7))

    def adapter(self, name: str) -> dict[str, Any]:
        return self.raw.get("adapters", {}).get(name, {})

    def adapter_enabled(self, name: str) -> bool:
        return bool(self.adapter(name).get("enabled", True))

    @property
    def browser(self) -> dict[str, Any]:
        return self.raw.get("browser", {})

    def resolve_profile_dir(self) -> Path:
        b = self.browser
        p = Path(b.get("profile_dir", "data/chrome-profile"))
        return p if p.is_absolute() else self.root / p
