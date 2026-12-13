"""The stuck-tool watchdog: one tool call that hangs must not leave Tony silent and busy until he's restarted.

Every tool call runs in its own thread while the agent watches it:
  - after `note_after` seconds it says which step is still running (the dashboard / Telegram progress line);
  - after `give_up_after` seconds of real work it stops waiting and tells the model the step got stuck, so he
    answers with the rest. An approved (risky) action is never given up on: it may be halfway through
    publishing or sending, and abandoning it could lead to it being done twice. It only gets the notes;
  - the user saying stop ends the wait at once.
Time spent waiting for the user (an approval, a question, a password, a sign-in code) doesn't count: the clock
pauses while a channel is waiting on them. Python can't kill a thread, so a step given up on may still finish by
itself later; the model is told not to start it again.
"""
from __future__ import annotations

import contextvars
import re
import threading
import time
from typing import Any, Callable

from jarvis import channels
from jarvis.skills.base import SkillError

# tools that legitimately run for a long time (downloads, installs, builds, videos, updates, deep research)
NO_TIME_LIMIT = frozenset({
    "backup_memory", "make_coloring_book", "make_coloring_page", "install_app", "build_app", "build_project",
    "download_file", "kali_tools", "install_security_tool", "download_free_music", "update_yourself", "make_video",
    "run_shell", "deep_research", "start_tasks",
})


# errors a library gives when it's used from a thread other than the one it expects (Windows COM objects, asyncio,
# signal handlers, Playwright's sync API): the call didn't happen, so it's simply run again on the agent's thread
THREAD_TROUBLE = re.compile(
    r"\bthread\b|CoInitiali[sz]e|apartment|marshall?ed for a different|greenlet|event loop|-2147221008|-2147417842"
    r"|0x800401F0|0x8001010E|signal only works in main", re.I)


def thread_trouble(e: BaseException) -> bool:
    return not isinstance(e, SkillError) and bool(THREAD_TROUBLE.search(f"{type(e).__name__}: {e}"))


class Stuck(SkillError):
    """The step didn't finish in time (or the user said stop) and the agent stopped waiting for it."""


def run_watched(fn: Callable[[], Any], name: str, *, note_after: float, give_up_after: float, may_give_up: bool,
                progress: Callable[[str], None] | None = None, stop: threading.Event | None = None,
                what: str = "", tick: float = 1.0) -> Any:
    """fn() in its own thread (same context: channel, task, user text), watched as described above."""
    box: dict[str, Any] = {}
    done = threading.Event()
    clock = channels.WaitClock()
    ctx = contextvars.copy_context()
    ctx.run(channels.use_clock, clock)

    def work() -> None:
        try:
            box["result"] = fn()
        except BaseException as e:          # handed back to the agent's thread as it is
            box["error"] = e
        finally:
            done.set()

    worker = threading.Thread(target=lambda: ctx.run(work), daemon=True, name=f"tool-{name}")
    worker.start()
    busy, noted, last = 0.0, False, time.monotonic()
    label = what or name
    while not done.wait(tick):
        now = time.monotonic()
        if not clock.waiting:               # time waiting for the user's answer doesn't count
            busy += now - last
        last = now
        if stop is not None and stop.is_set():
            raise Stuck(f"the user said stop while {label} was still running, so I stopped waiting for it"
                        + ("" if may_give_up else " (it was an approved action: it may still finish by itself)")
                        + ". Don't run it again. Say it was stopped, and what was done before it.")
        if not noted and note_after and busy >= note_after:
            noted = True
            if progress:
                try:
                    progress(f"still working on {label} ({int(busy // 60)} min so far)…")
                except Exception:
                    pass
        if may_give_up and give_up_after and busy >= give_up_after:
            mins = max(1, round(busy / 60))
            if progress:
                try:
                    progress(f"⚠️ {label} got stuck; I've stopped waiting for it")
                except Exception:
                    pass
            raise Stuck(f"{name} got stuck: no result after {mins} min, so I stopped waiting for it. It may still "
                        "finish by itself in the background, so don't run it again now. Tell the user plainly which "
                        "step got stuck, then carry on with the rest of the job or answer with what you have.")
    if "error" in box:
        raise box["error"]
    return box.get("result")
