"""Things only ONE task may use at a time.

There is one screen, one mouse and one keyboard: two tasks clicking and typing at once would type into each other's
windows. A task that uses them holds the desktop until its turn ends; another task that needs them waits its turn
(and is told which task has them). Web pages don't need this: each task works in its own browser tab.
"""
from __future__ import annotations

import threading
import time

DESKTOP_TOOLS = frozenset({"click_on_screen", "keyboard_input", "control_window", "close_app", "open_app",
                           "open_folder", "send_screenshot", "desktop_switch_tab"})
WAIT = 15 * 60               # how long a task waits for the screen before giving up


class Lease:
    def __init__(self, name: str):
        self.name = name
        self._cond = threading.Condition()
        self.holder = None           # the agent holding it
        self.label = ""              # in words: 'task 2 (publish the posts)' / 'our conversation'

    def acquire(self, who, label: str = "", timeout: float = WAIT, on_wait=None) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            told = False
            while self.holder is not None and self.holder is not who:
                if not told and on_wait is not None:
                    try:
                        on_wait(self.label)
                    except Exception:
                        pass
                    told = True
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 5))
            self.holder, self.label = who, label or self.label
            return True

    def release(self, who) -> None:
        with self._cond:
            if self.holder is who:
                self.holder, self.label = None, ""
                self._cond.notify_all()

    def busy_with(self) -> str:
        return self.label if self.holder is not None else ""


DESKTOP = Lease("the screen, mouse and keyboard")
