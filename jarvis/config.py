from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def load_env_file(path: str | Path | None = None) -> list[str]:
    """Load KEY=VALUE lines from ~/.jarvis/env into os.environ so API keys work
    however Tony is launched (not only via setup.bat / setup.command).

    Tolerant of real-world mistakes: a .txt twin of the file, UTF-8/UTF-16 with or
    without a BOM, surrounding quotes, blank lines and # comments. Existing
    environment variables are never overwritten. Returns the names it set.
    """
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    else:
        base = Path("~/.jarvis").expanduser()
        candidates += [base / "env", base / "env.txt", base / ".env"]

    raw = None
    for p in candidates:
        try:
            if p.is_file():
                raw = p.read_bytes()
                break
        except OSError:
            continue
    if not raw:
        return []

    text = None
    for enc in ("utf-8-sig", "utf-16", "utf-8", "latin-1"):
        try:
            text = raw.decode(enc)
            if "\x00" not in text:  # a bad decode of UTF-16 leaves NULs
                break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        return []

    set_names: list[str] = []
    for line in text.replace("\x00", "").splitlines():
        line = line.strip().lstrip("﻿")
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        val = val.strip().strip('"').strip("'").strip()
        if key and val and key not in os.environ:
            os.environ[key] = val
            set_names.append(key)
    return set_names


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path).expanduser() if path else DEFAULT_CONFIG
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def expand(path: str) -> Path:
    return Path(path).expanduser().resolve()


def assistant_name(cfg: dict) -> str:
    return (cfg.get("assistant", {}) or {}).get("name") or "Jarvis"
