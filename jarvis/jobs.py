"""Tony doing several things at once.

Each task runs as its own worker: its own conversation (it starts from the last few messages of the main one), its
own browser tab, and its own record of what the user asked. Up to `tasks.max_parallel` run together; more wait their
turn. Things that can only be used by one at a time (the screen, mouse and keyboard) are taken in turns (leases.py).
Approvals and questions from a task come to the user labelled with the task ('[Task 2] …'), and every task reports
back when it's done. The user can list tasks and stop one.

Ways a task starts: the user says to do things at the same time / in the background (start_tasks), or sends a new
message on Telegram while Tony is still busy with the last one (it runs alongside instead of waiting in a queue).
"""
from __future__ import annotations

import contextvars
import datetime as dt
import logging
import re
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

CURRENT: contextvars.ContextVar["Job | None"] = contextvars.ContextVar("jarvis_job", default=None)
KEEP_DONE = 12


@dataclass
class Job:
    id: int
    instruction: str
    title: str
    status: str = "waiting"                  # waiting | running | done | failed | stopped
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    answer: str = ""
    stop: threading.Event = field(default_factory=threading.Event)
    agent: object = None

    @property
    def label(self) -> str:
        return f"task {self.id} ({self.title})"

    def line(self) -> str:
        took = (self.finished or time.time()) - self.started
        mins = f"{took / 60:.0f} min" if took >= 60 else f"{took:.0f} s"
        state = {"waiting": "waiting for a free slot", "running": f"running for {mins}",
                 "done": f"done ({mins})", "failed": "failed", "stopped": "stopped"}[self.status]
        out = f"Task {self.id}: {self.title}: {state}"
        if self.status in ("done", "failed") and self.answer:
            out += f"\n   → {' '.join(self.answer.split())[:220]}"
        return out


def short_title(instruction: str) -> str:
    t = re.sub(r"^\W*(please|tony|can you|could you|and|also|then)\b[,\s]*", "", instruction.strip(), flags=re.I)
    t = " ".join(t.split())
    return (t[:60] + "…") if len(t) > 60 else t


class JobChannel:
    """The user's conversation, as seen from a task: everything it asks or sends is labelled with the task."""

    def __init__(self, inner, job: Job):
        self.inner, self.job = inner, job

    def _tag(self, text: str) -> str:
        return f"[Task {self.job.id}: {self.job.title[:40]}] {text}"

    def confirm(self, desc: str) -> bool:
        return bool(self.inner.confirm(self._tag(desc))) if self.inner else False

    def confirm_timed(self, desc: str, seconds: float, ring: bool = True):
        fn = getattr(self.inner, "confirm_timed", None)
        if fn is None:
            return self.confirm(desc)
        return fn(self._tag(desc), seconds, ring)

    def ask(self, question: str, options: list[str]):
        return self.inner.ask(self._tag(question), options) if self.inner else None

    def ask_timed(self, question: str, options: list[str], seconds: float):
        fn = getattr(self.inner, "ask_timed", None)
        return fn(self._tag(question), options, seconds) if fn else self.ask(question, options)

    def ask_secret(self, question: str, seconds: float = 300):
        fn = getattr(self.inner, "ask_secret", None)
        return fn(self._tag(question), seconds) if fn else None

    def tell(self, text: str) -> None:
        fn = getattr(self.inner, "tell", None)
        if fn is not None:
            fn(self._tag(text))

    def send_file(self, path: str, caption: str = ""):
        fn = getattr(self.inner, "send_file", None)
        if fn is not None:
            return fn(path, self._tag(caption))
        from jarvis import channels
        return channels._fallback(path, self._tag(caption)) if channels._fallback else None


def reachable(app, origin):
    """Where a task should ask its questions. A dashboard turn ends when its reply is shown, so a task started from
    the dashboard asks on Telegram instead (when Telegram is linked)."""
    if origin is None or type(origin).__name__ != "WebChannel":
        return origin
    try:
        from jarvis.integrations import telegram as tg
        bot = tg.CURRENT
        if bot is not None and getattr(bot, "_running", False) and bot.chats():
            return tg.TelegramChannel(bot, bot.chats()[0])
    except Exception:
        pass
    return origin


class Jobs:
    def __init__(self, app, max_parallel: int = 3):
        self.app = app
        self.max_parallel = max(1, int(max_parallel))
        self._slots = threading.BoundedSemaphore(self.max_parallel)
        self._lock = threading.Lock()
        self._jobs: list[Job] = []
        self._next = 1

    # ---- starting -------------------------------------------------------------------------------------------------
    def start(self, instruction: str, title: str = "", origin=None, say=None) -> Job:
        with self._lock:
            job = Job(self._next, instruction.strip(), title.strip() or short_title(instruction))
            self._next += 1
            self._jobs.append(job)
            done = [j for j in self._jobs if j.status not in ("waiting", "running")]
            for old in done[:-KEEP_DONE]:
                self._jobs.remove(old)
        here = reachable(self.app, origin)
        seed = [dict(m) for m in (getattr(getattr(self.app, "agent", None), "history", None) or [])[-6:]]
        t = threading.Thread(target=self._work, args=(job, here, seed, say), daemon=True, name=f"task-{job.id}")
        t.start()
        return job

    def _worker(self, job: Job, seed: list[dict]):
        """A separate Tony for this task: same tools, memory and models; its own conversation."""
        from jarvis import channels
        from jarvis.agent import Agent
        cfg = self.app.cfg
        a = dict(cfg.get("agent") or {})
        a.update(resume_hours=0, resume_summary_days=0)
        main = getattr(self.app, "agent", None)
        w = Agent.from_config({**cfg, "agent": a}, self.app.router, self.app.registry, self.app.memory,
                              channels.confirm, learn=getattr(main, "learn", True),
                              context_provider=getattr(main, "context_provider", None))
        if main is not None and getattr(main, "session_id", None):
            w.session_id = main.session_id               # its messages belong to the same conversation
        w.history = seed
        w.track_task = False                             # the conversation's 'active task' stays the user's own
        w.task_label = job.label
        w.stop_flag = job.stop
        w.is_task = True
        return w

    def _work(self, job: Job, origin, seed: list[dict], say) -> None:
        from jarvis import channels
        from jarvis.integrations import browser as br
        channels.use(JobChannel(origin, job) if origin is not None else None)
        br.LANE.set(f"task-{job.id}")                     # its own browser tab
        CURRENT.set(job)
        say = say or self._say
        with self._slots:                                # at most max_parallel at once; the rest wait here
            if job.stop.is_set():
                job.status, job.finished = "stopped", time.time()
                return
            job.status, job.started = "running", time.time()
            try:
                w = job.agent = self._worker(job, seed)
                job.answer = w.run(job.instruction) or ""
                job.status = "stopped" if job.stop.is_set() else "done"
            except Exception as e:
                log.exception("task %s failed", job.id)
                try:
                    from jarvis.llm.router import friendly
                    job.answer = friendly(e)
                except Exception:
                    job.answer = f"{type(e).__name__}: {e}"
                job.status = "failed"
            finally:
                job.finished = time.time()
                b = getattr(next(iter(self.app.registry.skills.values()), None), "ctx", None)
                b = getattr(b, "_browser", None)
                if b is not None:
                    b.release_lane(f"task-{job.id}")
        head = {"done": "✅", "failed": "❌", "stopped": "⏹"}.get(job.status, "•")
        say(f"{head} Task {job.id} ({job.title}) {job.status}:\n{job.answer}".rstrip())

    def _say(self, text: str) -> None:
        rt = getattr(self.app, "runtime", None)
        if rt is not None:
            rt.say(text, alert=True, remember=True)

    # ---- looking and stopping -------------------------------------------------------------------------------------
    def all(self) -> list[Job]:
        with self._lock:
            return list(self._jobs)

    def running(self) -> list[Job]:
        return [j for j in self.all() if j.status in ("waiting", "running")]

    def find(self, which: str) -> list[Job]:
        w = (which or "").strip().lower()
        live = self.running()
        if not w or w in ("all", "everything", "them", "all of them"):
            return live
        m = re.search(r"\d+", w)
        if m:
            return [j for j in self.all() if j.id == int(m.group(0))]
        words = set(re.findall(r"[a-z]{3,}", w)) - {"the", "task", "one", "stop", "cancel"}
        return [j for j in live if words and words & set(re.findall(r"[a-z]{3,}", j.title.lower()))]

    def stop(self, which: str = "") -> list[Job]:
        hit = [j for j in self.find(which) if j.status in ("waiting", "running")]
        for j in hit:
            j.stop.set()
        return hit

    def describe(self) -> str:
        jobs = self.all()
        if not jobs:
            return "I'm not working on any tasks in the background."
        live = [j for j in jobs if j.status in ("waiting", "running")]
        head = (f"{len(live)} task(s) going now (up to {self.max_parallel} at once):" if live
                else "No tasks running now. Recent ones:")
        lines = [j.line() for j in (live + [j for j in jobs if j not in live][-5:])]
        return head + "\n" + "\n".join(lines)


def for_app(app) -> Jobs:
    j = getattr(app, "jobs", None)
    if j is None:
        n = int(((getattr(app, "cfg", {}) or {}).get("tasks") or {}).get("max_parallel", 3) or 3)
        j = Jobs(app, n)
        try:
            app.jobs = j
        except Exception:
            pass
    return j
