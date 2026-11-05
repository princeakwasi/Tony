"""Background services shared by every interface: reminders, proactive messages (planning, warnings, follow-ups)
and the daily blog job. Messages fan out to all attached outputs (terminal, Telegram)."""
from __future__ import annotations

import logging
import re
from typing import Protocol

from jarvis.proactive import ProactiveLoop
from jarvis.scheduler import DailyJob, ReminderWatcher

log = logging.getLogger(__name__)


class Output(Protocol):
    def notify(self, text: str, alert: bool) -> None: ...
    def blog_draft(self, draft_id: int) -> None: ...


class Runtime:
    def __init__(self, app, outputs: list[Output]):
        self.app = app
        self.outputs = outputs
        self._stoppers = []

    def say(self, text: str, alert: bool = False, remember: bool = True) -> None:
        """Proactive message: recorded once in the conversation, delivered to every output."""
        if remember:
            self.app.agent.inject_assistant(text)
        for o in self.outputs:
            try:
                o.notify(text, alert)
            except Exception:
                log.exception("output failed")

    def start(self) -> None:
        w = ReminderWatcher(self.app.memory, lambda r: self.say(f"⏰ Reminder: {r['text']}", alert=True))
        w.start()
        self._stoppers.append(w.stop)
        loop = ProactiveLoop(self.app.agent.proactive, lambda m, alert: self.say(m, alert))
        loop.start()
        self._stoppers.append(loop.stop)
        blog_at = self.app.cfg.get("blog", {}).get("daily_draft_time")
        if blog_at:
            job = DailyJob(blog_at, self._blog_job, "~/.jarvis/blog_daily_last")
            job.start()
            self._stoppers.append(job.stop)

    def _blog_job(self) -> None:
        from jarvis.blog_daily import run_daily
        from jarvis.skills.base import SkillContext

        results = run_daily(SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router), notify=lambda t, m: None)
        ids = [int(i) for r in results for i in re.findall(r"^Draft #(\d+)", r)]
        if not ids:
            self.say("📰 Daily blog: " + (" | ".join(results) or "no draft today"), alert=True, remember=False)
        for pid in ids:
            for o in self.outputs:
                try:
                    o.blog_draft(pid)
                except Exception:
                    log.exception("blog draft delivery failed")

    def stop(self) -> None:
        for s in self._stoppers:
            s()
