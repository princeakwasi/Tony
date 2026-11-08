"""Tony's log file (~/.jarvis/logs/tony.log): warnings from everything, plus a short activity trail (which skills
were offered and used, tool errors, declined actions). No message text is written. `jarvis logs` shows the end."""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

ACTIVITY = "jarvis.activity"


def log_path() -> Path:
    return Path(os.environ.get("JARVIS_LOG_FILE", "~/.jarvis/logs/tony.log")).expanduser()


def setup_file_logging() -> Path | None:
    path = log_path()
    root = logging.getLogger()
    if any(getattr(h, "_tony", False) for h in root.handlers):
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    except OSError:
        return None
    handler._tony = True  # type: ignore[attr-defined]
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
    root.addHandler(handler)            # warnings and errors from everything
    act = logging.getLogger(ACTIVITY)   # the activity trail goes to the file only, not the console
    act.setLevel(logging.INFO)
    act.propagate = False
    act.addHandler(handler)
    return path


def tail(n: int = 40) -> str:
    path = log_path()
    if not path.is_file():
        return f"No log yet ({path}). Use Tony a bit, then run this again."
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-n:])
