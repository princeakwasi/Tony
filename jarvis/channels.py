"""Where the current conversation is happening (terminal, Telegram...), so confirmations and questions from skills
go back to the same place. Each worker thread sets its channel; background threads have none (deny / no answer)."""
from __future__ import annotations

import contextvars
from typing import Protocol


class Channel(Protocol):
    def confirm(self, desc: str) -> bool: ...
    def ask(self, question: str, options: list[str]) -> str | None: ...


_current: contextvars.ContextVar[Channel | None] = contextvars.ContextVar("jarvis_channel", default=None)


def use(channel: Channel | None) -> None:
    _current.set(channel)


def current() -> Channel | None:
    return _current.get()


def confirm(desc: str) -> bool:
    ch = _current.get()
    return bool(ch and ch.confirm(desc))


def confirm_timed(desc: str, seconds: float, ring: bool = True) -> bool | None:
    """Ask yes/no and wait at most `seconds`. -> True / False, or None when nobody answered in time (only a channel
    that can tell 'no answer' from 'no' says None; others answer as confirm() does). ring=False: don't phone the
    user about it (an action that goes ahead by itself if they don't answer)."""
    ch = _current.get()
    if ch is None:
        return False
    fn = getattr(ch, "confirm_timed", None)
    if fn is None:
        return bool(ch.confirm(desc))
    return fn(desc, seconds, ring)


def ask_timed(question: str, options: list[str], seconds: float) -> str | None:
    """Ask a question and wait at most `seconds` (no phone call about it). None = no answer in time, or nobody to ask."""
    ch = _current.get()
    if ch is None:
        return None
    fn = getattr(ch, "ask_timed", None)
    return fn(question, options, seconds) if fn else ch.ask(question, options)


def ask(question: str, options: list[str]) -> str | None:
    ch = _current.get()
    return ch.ask(question, options) if ch else None


_fallback = None    # set by the runtime: how a BACKGROUND job (no conversation of its own) gets a file to the user


def set_fallback(fn) -> None:
    global _fallback
    _fallback = fn


def send_file(path: str, caption: str = "") -> str | None:
    """Give the user a file (screenshot, document, song) where they're talking to Tony. Returns where it went
    ("Telegram", "the dashboard", ...), or None if there's no way to deliver files. Background jobs (a page watch, the
    self-test, a share retry) have no conversation of their own: their files go to every place the user gets
    Tony's messages."""
    ch = _current.get()
    fn = getattr(ch, "send_file", None) if ch else None
    if fn:
        return fn(path, caption)
    return _fallback(path, caption) if _fallback else None


_progress: contextvars.ContextVar = contextvars.ContextVar("jarvis_progress", default=None)


def set_progress(fn) -> None:
    """The current turn's progress line ("publishing 2 of 5…"), shown on the dashboard and Telegram."""
    _progress.set(fn)


def progress(message: str) -> None:
    fn = _progress.get()
    if fn:
        try:
            fn(message)
        except Exception:
            pass
