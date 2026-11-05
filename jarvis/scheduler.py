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
