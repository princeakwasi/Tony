"""Overnight jobs: "tonight, research X and have a report ready by morning".

A job is queued now and worked on at night (default from 23:30), while the laptop stays awake (Tony asks Windows
not to sleep while a job runs). The work is a fixed pipeline, so the AI can't wander off or wait on approvals:
  1. plan: the strongest model splits the task into 3-6 focused questions
  2. research: web search for each question, then read the best pages
  3. write: one clear report (Markdown) with sources, saved to Documents/Tony Reports
The report is announced in the morning (default 07:00) on the dashboard and Telegram, not in the middle of the night.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)
KEY = "overnight:jobs"
DEFAULTS = {"start": "23:30", "deliver": "07:00", "max_pages": 8}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("overnight") or {})}


def _t(s: str) -> dt.time:
    return dt.time.fromisoformat(str(s))


def jobs(memory) -> list[dict]:
    try:
        return json.loads(memory.kv_get(KEY, "[]") or "[]")
    except ValueError:
        return []


def _save(memory, items: list[dict]) -> None:
    memory.kv_set(KEY, json.dumps(items[-50:]))


def add_job(memory, task: str, deliver: str = "") -> dict:
    job = {"id": uuid.uuid4().hex[:8], "task": task.strip(), "status": "queued", "deliver": deliver,
           "created": dt.datetime.now().astimezone().isoformat(timespec="minutes"), "report": "", "note": ""}
    items = jobs(memory)
    items.append(job)
    _save(memory, items)
    return job


def update(memory, job_id: str, **fields) -> None:
    items = jobs(memory)
    for j in items:
        if j["id"] == job_id:
            j.update(fields)
    _save(memory, items)


def in_window(now: dt.datetime, start: str, deliver: str) -> bool:
    """Night time: from `start` (e.g. 23:30) until `deliver` (e.g. 07:00), across midnight."""
    a, b, t = _t(start), _t(deliver), now.time()
    return (t >= a or t < b) if a > b else (a <= t < b)


# ---- the work --------------------------------------------------------------------------------

PLAN = """Break this research task into 3 to 6 focused web-search questions that together answer it well.
Task: {task}
Today is {today}. Reply with JSON only: {{"title": "short report title", "questions": ["...", "..."]}}"""

WRITE = """Write a clear, useful report for the user from the research notes below.
Task: {task}
Rules: start with a 3-5 line summary of the answer; then sections with headings; be specific (names, numbers,
prices, dates) and practical; say plainly where sources disagree or information is missing; never invent facts
that aren't in the notes; cite sources inline as [1], [2] using the numbered list; end with a "Sources" list.
Write in Markdown.

Research notes:
{notes}"""


def _ask(router, prompt: str, json_mode: bool = False) -> str:
    last = ""
    for role in ("reasoning", "writer", "chat"):
        if not getattr(router, "chains", {}).get(role):
            continue
        try:
            return router.chat(role, [{"role": "user", "content": prompt}], json_mode=json_mode, temperature=0.3,
                               max_wait=300, skip_local=True).content or ""
        except Exception as e:
            last = str(e)
    raise RuntimeError(f"no AI model could do this right now ({last[:160]})")


NOTES = """You are building your OWN reference notes on a topic, to answer future questions accurately.
Topic: {task}
Today is {today}.
Write compact Markdown notes from the research below: the key facts, numbers, names, prices, dates, how-tos and
current state of things, grouped under short headings. Mark anything time-sensitive with the date it was true.
Only use what's in the research; note disagreements; cite sources as [1], [2]; end with a "Sources" list.
No introduction, no advice to the reader: just the facts.

Research:
{notes}"""


def run_job(job: dict, ctx, say: Callable[[str], None] = lambda m: None, style: str = "report",
            folder: Path | None = None) -> Path:
    """Plan -> search -> read -> write. Returns the report (or, with style='notes', the study notes) path."""
    from jarvis.skills.web import FetchPage, WebSearch
    router, cfg = ctx.router, ctx.config or {}
    task = job["task"]
    say("planning")
    raw = _ask(router, PLAN.format(task=task, today=dt.date.today().strftime("%A %d %B %Y")), json_mode=True)
    m = re.search(r"\{.*\}", raw, re.S)
    plan = json.loads(m.group(0)) if m else {}
    questions = [q for q in (plan.get("questions") or []) if isinstance(q, str) and q.strip()][:6] or [task]
    title = str(plan.get("title") or task)[:90]
    sources: list[tuple[str, str]] = []
    notes = []
    search, fetch = WebSearch(ctx), FetchPage(ctx)
    budget = int(settings(cfg)["max_pages"])
    for q in questions:
        say(f"researching: {q}")
        try:
            results = search.run(q, max_results=5)
        except Exception as e:
            notes.append(f"## {q}\n(search failed: {e})")
            continue
        notes.append(f"## {q}\nSearch results:\n{results[:2500]}")
        for url in re.findall(r"^(https?://\S+)$", results, re.M)[:2]:
            if budget <= 0 or any(u == url for _, u in sources):
                continue
            try:
                text = fetch.run(url, max_chars=4000)
            except Exception:
                continue
            budget -= 1
            sources.append((q, url))
            notes.append(f"[{len(sources)}] {url}\n{text}")
        time.sleep(1)
    say("writing the report")
    numbered = "\n".join(f"[{i}] {u}" for i, (_, u) in enumerate(sources, 1))
    research = ("\n\n".join(notes) + "\n\nNumbered sources:\n" + numbered)[:60000]
    if style == "notes":
        body = _ask(router, NOTES.format(task=task, notes=research, today=dt.date.today().isoformat()))
    else:
        body = _ask(router, WRITE.format(task=task, notes=research))
    folder = folder or Path.home() / "Documents" / "Tony Reports"
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")[:60] or "report"
    if style == "notes":   # one file per topic, replaced when re-studied, so the library holds the latest
        path = folder / f"{re.sub(r'[^A-Za-z0-9]+', '-', task).strip('-')[:60].lower() or 'topic'}.md"
        path.write_text(f"# {task}\n\n*Tony's own notes, researched {dt.date.today().isoformat()}.*\n\n{body.strip()}\n",
                        encoding="utf-8")
        return path
    path = folder / f"{dt.date.today().isoformat()}-{slug}.md"
    path.write_text(f"# {title}\n\n*Prepared overnight by Tony. Task: {task}*\n\n{body.strip()}\n", encoding="utf-8")
    return path


def summary_of(path: Path, lines: int = 5) -> str:
    text = path.read_text(encoding="utf-8")
    body = [ln for ln in text.splitlines()[2:] if ln.strip() and not ln.startswith(("*Prepared", "#"))]
    return "\n".join(body[:lines])


# ---- keeping Windows awake while working -------------------------------------------------------

def keep_awake(on: bool) -> None:
    try:
        import ctypes
        import os
        if os.name != "nt":
            return
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


# ---- the background runner ----------------------------------------------------------------------

class OvernightRunner:
    def __init__(self, app, say: Callable[[str], None], interval: float = 120, clock=None):
        self.app, self.say, self.interval = app, say, interval
        self.clock = clock or (lambda: dt.datetime.now().astimezone())
        self._stop = threading.Event()
        self._busy = False

    def tick(self) -> None:
        from jarvis.skills.base import SkillContext
        cfg = self.app.cfg
        st = settings(cfg)
        now = self.clock()
        items = jobs(self.app.memory)
        # deliver finished reports in the morning (or at once, if it's already daytime)
        for j in items:
            deliver = j.get("deliver") or st["deliver"]
            if j["status"] in ("done", "failed") and not in_window(now, st["start"], deliver):
                if j["status"] == "done":
                    self.say(f"🌙 Your overnight report is ready: {j['title']}\n{j['summary']}\n\nFull report: {j['report']}")
                else:
                    self.say(f"🌙 I couldn't finish the overnight job '{j['task'][:80]}': {j['note']}")
                update(self.app.memory, j["id"], status=j["status"] + "-delivered")
        queued = [j for j in items if j["status"] == "queued" and (j.get("now") or in_window(now, st["start"], j.get("deliver") or st["deliver"]))]
        if self._busy:
            return
        if not queued:
            self._study(now, st)
            return
        job = queued[0]
        self._busy = True
        update(self.app.memory, job["id"], status="running")
        keep_awake(True)
        try:
            ctx = SkillContext(config=cfg, memory=self.app.memory, router=self.app.router)
            path = run_job(job, ctx, say=lambda m: update(self.app.memory, job["id"], stage=m))
            title = path.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
            update(self.app.memory, job["id"], status="done", report=str(path), title=title, summary=summary_of(path))
        except Exception as e:
            log.exception("overnight job failed")
            update(self.app.memory, job["id"], status="failed", note=str(e)[:300])
        finally:
            keep_awake(False)
            self._busy = False

    def _study(self, now: dt.datetime, st: dict) -> None:
        """Night time with no jobs waiting: study one due topic (up to topics_per_night per night)."""
        from jarvis import selfstudy
        from jarvis.skills.base import SkillContext
        ss = selfstudy.settings(self.app.cfg)
        if not ss["enabled"] or not in_window(now, st["start"], st["deliver"]):
            return
        night = (now - dt.timedelta(hours=12)).date().isoformat()
        done = json.loads(self.app.memory.kv_get("study:night", "{}") or "{}")
        if done.get("night") != night:
            done = {"night": night, "count": 0}
        if done["count"] >= int(ss["topics_per_night"]):
            return
        todo = selfstudy.due(self.app.memory, self.app.cfg, today=now.date())
        if not todo:
            return
        self._busy = True
        keep_awake(True)
        try:
            ctx = SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            selfstudy.study(self.app.memory, ctx, todo[0])
            log.info("self-study: learned about %s", todo[0]["topic"])
        except Exception:
            log.exception("self-study failed")
        finally:
            done["count"] += 1   # a failed topic still counts, so a broken one can't eat the whole night
            self.app.memory.kv_set("study:night", json.dumps(done))
            keep_awake(False)
            self._busy = False

    def start(self) -> None:
        def loop():
            while not self._stop.wait(self.interval):
                try:
                    self.tick()
                except Exception:
                    log.exception("overnight runner failed")
        threading.Thread(target=loop, daemon=True, name="overnight").start()

    def stop(self) -> None:
        self._stop.set()
