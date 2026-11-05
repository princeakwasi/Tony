"""One-shot daily briefing that composes other skills. Unconfigured sections are skipped quietly."""
from __future__ import annotations

from jarvis.memory.personal import personal

from .base import Skill, SkillError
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
        ctx, cfg = self.ctx, self.ctx.config
        sections = [f"Date: {now_string()}"]

        def add(title, fn):
            try:
                out = fn()
                if out:
                    sections.append(f"{title}:\n{out}")
            except SkillError as e:
                if "not set up" not in str(e) and "no location" not in str(e) and "not set" not in str(e) and "no calendar" not in str(e):
                    sections.append(f"{title}: unavailable ({e})")

        if cfg.get("user", {}).get("location"):
            add("Weather", lambda: Weather(ctx).run(days=1))
        if sources(cfg):
            add("Calendar today", lambda: CalendarEvents(ctx).run(days=1))
        tasks = personal(ctx.memory).list_tasks("open", due_within_days=0)
        if tasks:
            sections.append("Tasks due/overdue:\n" + "\n".join(fmt_task(t) for t in tasks[:10]))
        add("Reminders", lambda: (r if (r := ListReminders(ctx).run()) != "No upcoming reminders." else ""))
        add("Birthdays this week", lambda: (b if not (b := UpcomingBirthdays(ctx).run(days=7)).startswith("No birthdays") else ""))
        if cfg.get("email", {}).get("address"):
            add("Unread email", lambda: CheckEmail(ctx).run(unread_only=True, max_results=5))
        if include_news:
            add("Headlines", lambda: News(ctx).run(max_results=4))
        return "\n\n".join(sections) + "\n\n(Present this as a brief, friendly briefing; highlight what needs action.)"
