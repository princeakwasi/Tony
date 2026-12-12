"""Long tool results are kept whole instead of being cut off and lost.

A result longer than Tony can show the model at once (a long web page, file, email or command output) is saved to
~/.jarvis/spill. The model sees the start (and, for command output, the end) plus a short reference like r1a2b3c4d,
and reads on with the read_more tool: from a position, or by finding a word in it. Only the newest files are kept,
none older than two days: it's a scratch store, not a record.
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

SHOW = 7000              # how much of a long result a tool shows at once (the agent loop's own cap is 8000)
PART = 6000              # how much read_more returns per call
KEEP_FILES = 40
KEEP_DAYS = 2
MAX_KEEP = 2_000_000     # characters; anything beyond this isn't kept
REF = re.compile(r"r[0-9a-f]{8}")
NOTE = re.compile(r"call read_more\(ref=\"(r[0-9a-f]{8})\"")


def folder() -> Path:
    return Path("~/.jarvis/spill").expanduser()


def keep(text: str) -> str | None:
    """Save the whole text. Returns its reference, or None if it couldn't be saved."""
    try:
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        ref = "r" + uuid.uuid4().hex[:8]
        (d / f"{ref}.txt").write_text(text[:MAX_KEEP], encoding="utf-8")
        _tidy(d)
        return ref
    except OSError:
        log.debug("couldn't keep a long result", exc_info=True)
        return None


def _tidy(d: Path) -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    try:
        files = sorted(d.glob("r*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for i, p in enumerate(files):
        try:
            if i >= KEEP_FILES or p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


def load(ref: str) -> str | None:
    """The kept text for a reference, or None (unknown, tidied away, or not a reference at all)."""
    ref = (ref or "").strip().strip("\"'")
    if not REF.fullmatch(ref):
        return None
    try:
        return (folder() / f"{ref}.txt").read_text(encoding="utf-8")
    except OSError:
        return None


def clip(text: str, limit: int = SHOW, tail: int = 0) -> str:
    """The text as it is when it fits. Otherwise its start (plus `tail` characters of its end), with a note saying
    where the whole text is kept and how to read on. If it can't be kept, the old plain cut."""
    if len(text) <= limit:
        return text
    ref = keep(text)
    if not ref:
        return text[:limit] + f"\n... [truncated, {len(text)} chars total]"
    tail = max(0, min(tail, limit // 3))
    head = text[:limit - tail]
    end = text[-tail:] if tail else ""
    note = (f"\n... [cut: {len(text)} characters in all; shown: the first {len(head)}"
            + (f" and the last {tail}" if tail else "")
            + f". The whole text is kept: call read_more(ref=\"{ref}\", start={len(head)}) to read on from here, or "
            f"read_more(ref=\"{ref}\", find=\"word\") to find something in it.]")
    return head + note + ("\n" + end if end else "")


def read(ref: str, start: int = 0, find: str = "") -> str:
    """Part of a kept text: PART characters from `start`, or the places where `find` occurs (case ignored)."""
    text = load(ref)
    if text is None:
        raise LookupError(f"there's no kept text called {ref!r} (kept texts are cleared after {KEEP_DAYS} days): "
                          "run the tool that produced it again")
    total = len(text)
    if find.strip():
        words = find.strip()
        hits = [m.start() for m in re.finditer(re.escape(words), text, flags=re.I)]
        if not hits:
            return f"'{words}' isn't anywhere in {ref} ({total} characters)."
        out, last_end = [], -1
        for pos in hits:
            a, b = max(0, pos - 300), min(total, pos + len(words) + 300)
            if a < last_end:                # overlaps the snippet before it
                continue
            out.append(f"[at {pos}] …{text[a:b]}…")
            last_end = b
            if len(out) >= 8:
                break
        more = len(hits) - len(out)
        return (f"'{words}' is in {ref} {len(hits)} time(s):\n\n" + "\n\n".join(out)
                + (f"\n\n(+{more} more; use start= to read around one)" if more > 0 else ""))
    start = max(0, int(start or 0))
    if start >= total:
        return f"{ref} has only {total} characters: nothing from {start} on."
    piece = text[start:start + PART]
    stop = start + len(piece)
    return (f"[{ref}: characters {start}-{stop} of {total}]\n{piece}"
            + (f"\n[more: read_more(ref=\"{ref}\", start={stop})]" if stop < total else "\n[that's the end]"))
