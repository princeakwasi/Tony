"""What makes Jarvis start conversations: a greeting with today's picture, deadline warnings as they approach,
and follow-up questions ('How did the interview go?') when they come due. Also builds the compact schedule
context injected into every prompt so the model always knows what's coming up."""
from __future__ import annotations

import datetime as dt
import logging
import threading
from typing import Callable

from jarvis.memory.personal import personal
from jarvis.memory.schedule import POINT_IN_TIME, schedule
from jarvis.timeparse import humanize_delta

log = logging.getLogger(__name__)


def _label(minutes: int) -> str:
    if minutes == 0:
        return "now"
    if minutes % 1440 == 0:
        return f"in {minutes // 1440} day{'s' if minutes > 1440 else ''}"
    if minutes % 60 == 0:
        return f"in {minutes // 60} hour{'s' if minutes > 60 else ''}"
    return f"in {minutes} min"


class Proactive:
    def __init__(self, memory, followup_gap_minutes: int = 30, config: dict | None = None):
        self.memory = memory
        self.planning = (config or {}).get("planning", {"enabled": False})
        self.cfg = config or {}
        self.review_days = int((config or {}).get("memory", {}).get("review_days", 7))
        self.gap = dt.timedelta(minutes=followup_gap_minutes)
        self._last_followup: dt.datetime | None = None
        from jarvis.companion import Companion
        self.companion = Companion(memory, config)

    # ---- context for every prompt --------------------------------------------------
    def prompt_context(self, now: dt.datetime | None = None) -> str:
        now = now or dt.datetime.now().astimezone()
        st = schedule(self.memory)
        soon = [o for o in st.agenda(now, now + dt.timedelta(hours=48)) if o["kind"] not in ("deadline", "exam")][:6]
        deadlines = [o for o in st.agenda(now - dt.timedelta(days=2), now + dt.timedelta(days=14)) if o["kind"] in ("deadline", "exam")][:6]
        tasks = [t for t in personal(self.memory).list_tasks("open") if t["due"]][:4]
        lines = []
        cfg = getattr(self, "cfg", None) or {}
        try:
            from jarvis.integrations import gcal
            if gcal.has_access(cfg):
                evs = gcal.list_events(cfg, now, now + dt.timedelta(hours=48), cache_seconds=600)[:6]
                if evs:
                    lines.append("Google Calendar (48h): " + "; ".join(
                        f"{e['title']} {e['start']:%a %H:%M}" if not e["all_day"] else f"{e['title']} {e['start']:%a} (all day)"
                        for e in evs))
        except Exception:
            pass
        if soon:
            lines.append("Coming up (48h): " + "; ".join(
                f"{o['title']} {o['occ_start']:%a %H:%M}" + ("" if o["all_day"] else "") for o in soon))
        if deadlines:
            lines.append("Deadlines: " + "; ".join(f"{o['title']} {o['occ_start']:%a %d %b %H:%M} ({humanize_delta(o['occ_start'], now)})"
                                                    for o in deadlines))
        if tasks:
            lines.append("Tasks with due dates: " + "; ".join(f"{t['title']} due {t['due']}" for t in tasks))
        try:
            from jarvis.publish_plan import prompt_line
            plan = prompt_line(self.memory)
        except Exception:
            plan = ""
        try:
            from jarvis.daily_drafts import prompt_line as drafts_line
            plan += drafts_line(self.cfg, self.memory)
        except Exception:
            pass
        try:
            from jarvis.skills.custom import prompt_line as skills_line
            plan += skills_line(self.cfg)
        except Exception:
            pass
        return (("\nThe user's schedule (use it naturally: connect requests to it, notice clashes, ask about progress "
                 "on near deadlines when relevant, but don't recite it unprompted):\n" + "\n".join(lines))
                if lines else "") + plan

    # ---- greeting -------------------------------------------------------------------
    def greeting(self, now: dt.datetime | None = None) -> str:
        now = now or dt.datetime.now().astimezone()
        part = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"
        st = schedule(self.memory)
        end_of_day = now.replace(hour=23, minute=59)
        today = [o for o in st.agenda(now, end_of_day) if o["kind"] not in ("deadline",)]
        deadlines = [o for o in st.agenda(now - dt.timedelta(hours=6), now + dt.timedelta(days=3)) if o["kind"] in ("deadline", "exam")]
        overdue = [t for t in personal(self.memory).list_tasks("open") if t["due"] and t["due"] < now.date().isoformat()]
        bits = [f"{part}!"]
        if today:
            bits.append("Today: " + ", ".join(
                f"{o['title']} ({'all day' if o['all_day'] else o['occ_start'].strftime('%H:%M')})" for o in today[:5]) + ".")
        if deadlines:
            bits.append("Deadlines soon: " + ", ".join(
                f"{o['title']} {humanize_delta(o['occ_start'], now)} ({o['occ_start']:%a %H:%M})" for o in deadlines[:4]) + ".")
        if overdue:
            bits.append(f"Overdue: {', '.join(t['title'] for t in overdue[:3])}.")
        plan_q = self._planning_question(now, greeting=True)
        q = None if plan_q else self._take_followup(now)
        if plan_q:
            bits.append(plan_q)
        elif q:
            bits.append(q)
        elif self._memory_review_due(now):
            n = len(self.memory.list_facts())
            bits.append(f"It's been a while since we checked my memory. I've got {n} things noted about you — "
                        "want to review them so I can fix anything out of date? (say 'review memory')")
        elif deadlines:
            bits.append(f"How's {deadlines[0]['title']} coming along?")
        elif len(bits) == 1:
            bits.append("Nothing urgent on your schedule. What are you working on today?")
        return " ".join(bits)

    def _memory_review_due(self, now: dt.datetime) -> bool:
        days = self.review_days
        if not days or len(self.memory.list_facts()) < 5:
            return False
        last = self.memory.kv_get("last_memory_review")
        if not last:
            self.memory.kv_set("last_memory_review", now.date().isoformat())  # start the clock, don't nag on day one
            return False
        try:
            return (now.date() - dt.date.fromisoformat(last)).days >= days
        except ValueError:
            return False

    # ---- periodic tick -----------------------------------------------------------------
    def tick(self, now: dt.datetime | None = None) -> list[tuple[str, bool]]:
        """Returns [(message, is_alert)]. Alerts also go to desktop notifications."""
        now = now or dt.datetime.now().astimezone()
        out: list[tuple[str, bool]] = []
        for a in schedule(self.memory).due_alerts(now):
            when = a["occ_start"]
            if a["kind"] in POINT_IN_TIME:
                msg = (f"⏰ {a['title']} is due now ({when:%H:%M})." if a["offset"] == 0
                       else f"⏰ Deadline {_label(a['offset'])}: {a['title']} ({when:%a %d %b %H:%M}).")
                if a["offset"] >= 1440:
                    msg += " Want me to help plan the remaining work?"
            else:
                loc = f" @ {a['location']}" if a.get("location") else ""
                msg = f"📅 {_label(a['offset']).capitalize()}: {a['title']}{loc} ({when:%a %H:%M})."
            out.append((msg, True))
        plan_q = self._planning_question(now)
        if plan_q:
            out.append((plan_q, True))
        else:
            q = self._take_followup(now)
            if q:
                out.append((q, False))
            elif not out:   # nothing else to say: maybe a human check-in or a getting-to-know-you question
                try:
                    c = self.companion.next_message(now, plan_reviewed_today=self._plan_asked_evening(now))
                except Exception:
                    log.exception("companion check failed")
                    c = None
                if c:
                    out.append((c, False))
        return out

    def _plan_asked_evening(self, now: dt.datetime) -> bool:
        if not self.planning.get("enabled", False):
            return False
        try:
            from jarvis.memory.planning import plans
            return bool((plans(self.memory).get(now.date()) or {}).get("asked_evening"))
        except Exception:
            return False

    # ---- daily planning ritual -----------------------------------------------------
    def _planning_question(self, now: dt.datetime, greeting: bool = False) -> str | None:
        if not self.planning.get("enabled", False):
            return None
        from jarvis.memory.planning import plans
        from jarvis.skills.planning_skills import fmt_plan

        ps = plans(self.memory)
        today = now.date()
        p = ps.get(today) or {}
        morning = dt.time.fromisoformat(self.planning.get("morning_time", "07:30"))
        evening = dt.time.fromisoformat(self.planning.get("evening_time", "20:30"))
        if (not p.get("items") and not p.get("asked_morning") and morning <= now.time() < dt.time(13, 0)):
            ps.mark(today, asked_morning=1)
            st = schedule(self.memory)
            fixed = [o for o in st.agenda(now, now.replace(hour=23, minute=59)) if o["kind"] not in ("deadline", "plan")]
            dl = [o for o in st.agenda(now, now + dt.timedelta(days=3)) if o["kind"] in ("deadline", "exam")]
            ctx = []
            if fixed and not greeting:  # the greeting already listed these
                ctx.append("You already have " + ", ".join(f"{o['title']} at {o['occ_start']:%H:%M}" for o in fixed[:4]))
            if dl and not greeting:
                ctx.append(f"{dl[0]['title']} is due {humanize_delta(dl[0]['occ_start'], now)}")
            lead = ("" if greeting else "Morning check-in. ") + (". ".join(ctx) + ". " if ctx else "")
            return lead + "What's your plan for today? Tell me your top priorities and roughly how long each takes, and I'll block out your day."
        if p.get("items") and not p.get("reviewed") and not p.get("asked_evening") and now.time() >= evening:
            ps.mark(today, asked_evening=1)
            return "How did today go? Here's what you planned:\n" + fmt_plan(p["items"]) + "\nWhich numbers did you finish?"
        return None

    def _take_followup(self, now: dt.datetime) -> str | None:
        if self._last_followup and now - self._last_followup < self.gap:
            return None  # don't pepper the user with questions
        st = schedule(self.memory)
        due = st.due_followups(now)
        if not due:
            return None
        f = due[0]
        st.set_followup(f["id"], "asked")
        self._last_followup = now
        return f["question"]


class ProactiveLoop:
    def __init__(self, engine: Proactive, emit: Callable[[str, bool], None], interval: float = 30):
        self.engine, self.emit, self.interval = engine, emit, interval
        self._stop = threading.Event()

    def start(self) -> None:
        def loop():
            while not self._stop.wait(self.interval):
                try:
                    for msg, alert in self.engine.tick():
                        self.emit(msg, alert)
                except Exception:
                    log.exception("proactive tick failed")

        threading.Thread(target=loop, daemon=True, name="proactive").start()

    def stop(self) -> None:
        self._stop.set()
