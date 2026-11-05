from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path).expanduser() if path else DEFAULT_CONFIG
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def expand(path: str) -> Path:
    return Path(path).expanduser().resolve()


def assistant_name(cfg: dict) -> str:
    return (cfg.get("assistant", {}) or {}).get("name") or "Jarvis"
