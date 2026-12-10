"""A ledger of actions Tony can take back.

Stateful skills record a reversible action right after it succeeds (writing a file, moving one, making a folder,
saving a Blogger draft). The `undo` skill then reverses the most recent one on the user's word — so the junk Tony
occasionally makes (an empty draft, a file written to the wrong place, a move that went sideways) is one sentence
away from being cleaned up, instead of a problem the user has to fix by hand.

Recording is silent and best-effort: it never changes what a skill returns and never breaks the action it followed.
Reversing is gated like any risky action (the user approves it first), and only ever touches something Tony did and
recorded here — never anything else on the machine or the blog.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import shutil
import time
from pathlib import Path

log = logging.getLogger(__name__)

KEY = "undo:stack"
MAX = 50                 # keep the last N reversible actions; older ones drop off
_clock = time.time


class UndoError(Exception):
    """A reversal that can't be done (the thing moved on, a backup is gone...). Shown to the user as-is."""


def _load(memory) -> list[dict]:
    try:
        return json.loads(memory.kv_get(KEY, "[]") or "[]")
    except (ValueError, AttributeError):
        return []


def _save(memory, rows: list[dict]) -> None:
    memory.kv_set(KEY, json.dumps(rows[-MAX:], ensure_ascii=False))


def record(memory, kind: str, payload: dict, description: str) -> str | None:
    """Push a reversible action onto the ledger. Best-effort: any failure here is swallowed so it can never break
    the action that just succeeded. -> the entry's id, or None."""
    if memory is None:
        return None
    try:
        rows = _load(memory)
        eid = f"{int(_clock() * 1000):x}{len(rows):02x}"[-8:]
        rows.append({"id": eid, "kind": kind, "payload": payload, "what": description,
                     "when": dt.datetime.now().strftime("%d %b %H:%M"), "undone": False})
        _save(memory, rows)
        return eid
    except Exception:
        log.debug("undo: couldn't record %s", kind, exc_info=True)
        return None


def recent(memory, n: int = 10) -> list[dict]:
    """The actions that can still be taken back, newest first."""
    return [r for r in reversed(_load(memory)) if not r.get("undone")][:n]


def find(memory, which: str = "") -> dict | None:
    """The entry to undo: '' / 'last' = the most recent; otherwise an id, or words from the description."""
    live = [r for r in reversed(_load(memory)) if not r.get("undone")]
    if not live:
        return None
    w = (which or "").strip().lower()
    if not w or w in ("last", "that", "it", "the last one", "last one"):
        return live[0]
    for r in live:
        if w == r["id"] or all(t in (r["what"] + " " + r["kind"]).lower() for t in re.findall(r"\w+", w)):
            return r
    return None


def mark_undone(memory, eid: str) -> None:
    rows = _load(memory)
    for r in rows:
        if r["id"] == eid:
            r["undone"] = True
    _save(memory, rows)


# --- backups + trash ---------------------------------------------------------

def _undo_dir(ctx) -> Path:
    from jarvis.config import expand
    wd = ((ctx.config or {}).get("python") or {}).get("workdir") or "~/jarvis-workspace"
    d = expand(str(wd)) / ".tony-undo"
    d.mkdir(parents=True, exist_ok=True)
    return d


def backup_file(ctx, path) -> str:
    """Copy a file aside before it's overwritten, so its old contents can be restored. -> the backup path, or ''."""
    try:
        dest = _undo_dir(ctx) / f"{int(_clock() * 1000):x}-{Path(path).name}"
        shutil.copy2(path, dest)
        return str(dest)
    except Exception:
        log.debug("undo: couldn't back up %s", path, exc_info=True)
        return ""


def _trash(path: Path) -> None:
    try:
        from send2trash import send2trash
        send2trash(str(path))
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass


# --- reversals, one per kind -------------------------------------------------

def _rev_file_write(ctx, p: dict) -> str:
    path = Path(p["path"])
    if not p.get("existed"):
        if path.exists():
            _trash(path)
        return f"Removed {path} (it wasn't there before I wrote it)."
    backup = p.get("backup") or ""
    if backup and Path(backup).is_file():
        shutil.copy2(backup, path)
        return f"Put back the previous contents of {path}."
    raise UndoError(f"I can't restore {path}: the backup of its old contents is gone.")


def _rev_file_move(ctx, p: dict) -> str:
    src, dst = Path(p["src"]), Path(p["dst"])
    if not dst.exists():
        raise UndoError(f"{dst} isn't there any more, so there's nothing to move back.")
    if src.exists():
        raise UndoError(f"{src} exists again; I won't overwrite it to move the file back.")
    src.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(dst), str(src))
    return f"Moved it back to {src}."


def _rev_folder_create(ctx, p: dict) -> str:
    path = Path(p["path"])
    if not path.exists():
        return f"{path} is already gone."
    if any(path.iterdir()):
        raise UndoError(f"{path} isn't empty any more, so I won't remove it.")
    path.rmdir()
    return f"Removed the empty folder {path}."


def _rev_blogger_draft(ctx, p: dict) -> str:
    from jarvis.skills.blog import blogger_request
    did = str(p.get("draft_id") or "")
    if not did:
        raise UndoError("I don't have that draft's id, so I can't delete it.")
    blogger_request(ctx, "DELETE", f"/posts/{did}")
    return f"Deleted the Blogger draft (id {did})."


_REVERSERS = {
    "file_write": _rev_file_write,
    "file_move": _rev_file_move,
    "folder_create": _rev_folder_create,
    "blogger_draft": _rev_blogger_draft,
}


def reverse(ctx, entry: dict) -> str:
    """Reverse one recorded action. -> a plain sentence of what was done. Raises UndoError when it can't."""
    fn = _REVERSERS.get(entry.get("kind"))
    if fn is None:
        raise UndoError(f"I don't know how to take back a {entry.get('kind')!r} action.")
    return fn(ctx, entry.get("payload") or {})
