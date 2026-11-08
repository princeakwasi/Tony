"""One-shot daily briefing that composes other skills. Unconfigured sections are skipped quietly."""
from __future__ import annotations

from jarvis.memory.personal import personal

from .base import Skill, SkillContext, SkillError
from .calendar_skill import CalendarEvents, sources
from .contacts import UpcomingBirthdays
from .email_skills import CheckEmail
from .knowledge import News
from .reminders import ListReminders
from .system import now_string
from .tasks import fmt_task
from .weather import Weather


class DailyBriefing(Skill):
    name = "daily_briefing"
    description = ("Morning/daily briefing in one go: date, weather, today's calendar, tasks due, reminders, birthdays, "
                   "unread email and top headlines. Use for 'good morning', 'brief me', 'what's my day look like'.")
    keywords = "briefing good morning brief me my day today overview summary agenda start"
    parameters = {"type": "object", "properties": {"include_news": {"type": "boolean", "default": True}}}

    def run(self, include_news: bool = True) -> str:
        from jarvis.morning_brief import build_brief

        cfg = dict(self.ctx.config)
        if not include_news:
            b = dict(cfg.get("briefing", {}) or {})
            b["news_count"] = 0
            cfg["briefing"] = b
        ctx = SkillContext(config=cfg, memory=self.ctx.memory, router=self.ctx.router)
        return build_brief(ctx)["text"] + "\n\n(Relay this brief to the user as it is; keep the sections.)"
