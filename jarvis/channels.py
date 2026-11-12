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


def ask(question: str, options: list[str]) -> str | None:
    ch = _current.get()
    return ch.ask(question, options) if ch else None


def send_file(path: str, caption: str = "") -> str | None:
    """Give the user a file (screenshot, document, song) where they're talking to Tony. Returns where it went
    ("Telegram", "the dashboard", ...), or None if this conversation has no way to deliver files."""
    ch = _current.get()
    fn = getattr(ch, "send_file", None) if ch else None
    return fn(path, caption) if fn else None
