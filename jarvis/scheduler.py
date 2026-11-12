"""Background thread that fires due reminders."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

log = logging.getLogger(__name__)


class ReminderWatcher:
    def __init__(self, memory, on_fire: Callable[[dict[str, Any]], None], interval: float = 10):
        self.memory = memory
        self.on_fire = on_fire
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> list[dict[str, Any]]:
        """Fire everything due (including reminders missed while Jarvis was closed)."""
        fired = []
        for r in self.memory.due_reminders():
            if self.memory.complete_reminder(r["id"]):
                try:
                    self.on_fire(r)
                except Exception:
                    log.exception("reminder callback failed")
                fired.append(r)
        return fired

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.check()
                except Exception:
                    log.exception("reminder check failed")
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=loop, daemon=True, name="reminders")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


class DailyJob:
    """Runs fn once per day at HH:MM local time (or on start if today's run was missed). Last run date is persisted."""

    def __init__(self, at: str, fn: Callable[[], None], state_path, interval: float = 30, until: str | None = None):
        import datetime as _dt
        from pathlib import Path

        self.at = _dt.datetime.strptime(at, "%H:%M").time()
        # no catch-up after this time (a "morning" brief shouldn't arrive at 9pm when Tony starts late)
        self.until = _dt.datetime.strptime(until, "%H:%M").time() if until else None
        self.fn = fn
        self.state = Path(state_path).expanduser()
        self.interval = interval
        self._stop = threading.Event()

    def due(self, now=None) -> bool:
        import datetime as _dt

        now = now or _dt.datetime.now()
        last = self.state.read_text().strip() if self.state.is_file() else ""
        if self.until and now.time() >= self.until:
            return False
        return now.time() >= self.at and last != now.date().isoformat()

    def mark(self, now=None) -> None:
        import datetime as _dt

        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text((now or _dt.datetime.now()).date().isoformat())

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    if self.due():
                        self.mark()  # mark first so a crash doesn't cause a retry storm
                        self.fn()
                except Exception:   # never let one bad day (unreadable state file, failing job) stop the thread
                    log.exception("daily job failed")
                self._stop.wait(self.interval)

        threading.Thread(target=loop, daemon=True, name="daily-job").start()

    def stop(self) -> None:
        self._stop.set()
