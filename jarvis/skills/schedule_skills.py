"""Schedule & deadlines: one agenda across schedule items, tasks, reminders and the calendar feed."""
from __future__ import annotations

import datetime as dt

from jarvis.memory.personal import personal
from jarvis.memory.schedule import FLEXIBLE, KINDS, POINT_IN_TIME, RECURRENCES, schedule
from jarvis.timeparse import TimeParseError, humanize_delta, parse_when

from .base import Skill, SkillError


def _when(ctx, text: str, what: str = "time"):
    try:
        return parse_when(text, day_first=ctx.config.get("user", {}).get("date_order", "DMY") != "MDY")
    except TimeParseError as e:
        raise SkillError(f"{e}. Ask the user for the {what} in a clearer form (e.g. 'Fri 20 Nov 5pm').") from e


def fmt_occ(o: dict, now: dt.datetime | None = None) -> str:
    s = o["occ_start"]
    if o["all_day"]:
        when = "all day"
    elif o["kind"] in POINT_IN_TIME:
        when = f"due {s:%H:%M}"
    else:
        when = f"{s:%H:%M}" + (f"-{o['occ_end']:%H:%M}" if o["occ_end"] > s else "")
    loc = f" @ {o['location']}" if o.get("location") else ""
    rec = f" (repeats {o['recurrence']})" if o.get("recurrence", "none") != "none" else ""
    return f"{when}  {o['title']} [{o['kind']}]{loc}{rec}  #{o['id']}"


def day_bounds(d: dt.date) -> tuple[dt.datetime, dt.datetime]:
    tz = dt.datetime.now().astimezone().tzinfo
    return dt.datetime.combine(d, dt.time.min, tzinfo=tz), dt.datetime.combine(d, dt.time(23, 59, 59), tzinfo=tz)


class AddScheduleItem(Skill):
    name = "add_schedule_item"
    description = ("Save a deadline, exam, class, meeting, appointment, work shift or event in the user's schedule, optionally "
                   "repeating (e.g. classes every Monday). Jarvis will warn them before it. Understands natural times like "
                   "'Fri 5pm', 'next Monday 9am', '30 Nov', 'in 3 days'. Reports clashes with existing commitments.")
    keywords = "deadline due date schedule exam class lecture meeting appointment shift event timetable add save remember when"
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "kind": {"type": "string", "enum": KINDS, "default": "event"},
            "when": {"type": "string", "description": "start (or due time for deadlines), natural language or YYYY-MM-DD HH:MM"},
            "end": {"type": "string", "description": "end time, e.g. '11:00' or 'Fri 17:00'"},
            "duration_minutes": {"type": "integer", "minimum": 1},
            "recurrence": {"type": "string", "enum": RECURRENCES, "default": "none"},
            "until": {"type": "string", "description": "last date for repeating items"},
            "location": {"type": "string", "default": ""},
            "notes": {"type": "string", "default": ""},
            "remind_minutes_before": {"type": "array", "items": {"type": "integer", "minimum": 0},
                                      "description": "override default warnings, e.g. [1440, 60]"},
        },
        "required": ["title", "when"],
    }

    def run(self, title: str, when: str, kind: str = "event", end: str = "", duration_minutes: int | None = None,
            recurrence: str = "none", until: str = "", location: str = "", notes: str = "",
            remind_minutes_before: list[int] | None = None) -> str:
        w = _when(self.ctx, when)
        start, all_day = w.at, not w.has_time
        if kind in POINT_IN_TIME and not w.has_time:  # a deadline on a date means end of that day
            start, all_day = start.replace(hour=23, minute=59), False
        stop = None
        if duration_minutes:
            stop = start + dt.timedelta(minutes=duration_minutes)
        elif end:
            e = _when(self.ctx, end, "end time")
            stop = dt.datetime.combine(start.date(), e.at.timetz()) if not e.has_date else e.at
            if stop <= start:
                raise SkillError(f"end ({stop:%a %H:%M}) is before start ({start:%a %H:%M})")
        elif kind not in POINT_IN_TIME and w.has_time:
            stop = start + dt.timedelta(minutes=60)
        last = _when(self.ctx, until, "end date").at.replace(hour=23, minute=59) if until else None
        st = schedule(self.ctx.memory)
        clashes = st.conflicts(start, stop) if stop else []
        iid = st.add(title, start, kind, stop, all_day, recurrence, last, location, notes, remind_minutes_before)
        item = st.get(iid)
        warn = ", ".join(f"{m // 1440}d" if m >= 1440 and m % 1440 == 0 else f"{m // 60}h" if m >= 60 and m % 60 == 0 else
                         ("at the time" if m == 0 else f"{m}min") for m in __import__("json").loads(item["remind"]))
        out = [f"Saved #{iid}: {title} [{kind}] on {start:%A %d %B %Y}" + ("" if all_day else f" at {start:%H:%M}")
               + (f" to {stop:%H:%M}" if stop and stop.date() == start.date() else f" to {stop:%a %d %b %H:%M}" if stop else "")
               + (f", repeating {recurrence}" + (f" until {last:%d %b %Y}" if last else "") if recurrence != "none" else "")
               + f" ({humanize_delta(start)}). Warnings: {warn or 'none'}."]
        if w.warning:
            out.append(f"CHECK WITH THE USER: {w.warning}. Ask which is right, then fix it with update_schedule_item.")
        if clashes:
            out.append("CLASH with: " + "; ".join(f"{c['title']} {c['occ_start']:%a %H:%M}-{c['occ_end']:%H:%M}" for c in clashes[:3])
                       + ". Point this out to the user and ask how they want to handle it.")
        return "\n".join(out)


class ListSchedule(Skill):
    name = "list_schedule"
    description = ("Show the user's schedule/agenda for today, tomorrow, this week, the next N days or a date: schedule items, "
                   "tasks due, reminders and calendar events together. Use for 'what's my schedule', 'what do I have on Friday'.")
    keywords = "schedule agenda timetable today tomorrow this week plans what do I have busy calendar day"
    parameters = {
        "type": "object",
        "properties": {
            "range": {"type": "string", "enum": ["today", "tomorrow", "this_week", "next_7_days", "next_30_days", "date"], "default": "today"},
            "date": {"type": "string", "description": "for range=date, e.g. 'Friday' or '20 Nov'"},
        },
    }

    def run(self, range: str = "today", date: str = "") -> str:
        today = dt.date.today()
        if range == "date":
            if not date:
                raise SkillError("range=date needs date")
            d0 = _when(self.ctx, date, "date").at.date()
            d1 = d0
        else:
            d0 = today + dt.timedelta(days=1) if range == "tomorrow" else today
            d1 = {"today": today, "tomorrow": d0, "this_week": today + dt.timedelta(days=6 - today.weekday()),
                  "next_7_days": today + dt.timedelta(days=6), "next_30_days": today + dt.timedelta(days=29)}[range]
        start, end = day_bounds(d0)[0], day_bounds(d1)[1]
        rows: list[tuple[dt.datetime, str]] = []
        for o in schedule(self.ctx.memory).agenda(start, end):
            rows.append((o["occ_start"], fmt_occ(o)))
        for t in personal(self.ctx.memory).list_tasks("open"):
            if t["due"] and d0.isoformat() <= t["due"] <= d1.isoformat():
                rows.append((day_bounds(dt.date.fromisoformat(t["due"]))[1], f"task due  {t['title']}  (task {t['id']})"))
        for r in self.ctx.memory.pending_reminders():
            if start <= r["due"] <= end:
                rows.append((r["due"], f"{r['due']:%H:%M}  reminder: {r['text']}"))
        rows += self._calendar(start, end)
        if not rows:
            return f"Nothing scheduled {range.replace('_', ' ') if range != 'date' else 'on ' + d0.strftime('%a %d %b')}."
        rows.sort(key=lambda r: r[0])
        out, cur = [], None
        for when, line in rows:
            label = when.strftime("%A %d %B")
            if label != cur:
                out.append(("" if not out else "\n") + label + (" (today)" if when.date() == today else ""))
                cur = label
            out.append("  " + line)
        overdue = [t for t in personal(self.ctx.memory).list_tasks("open") if t["due"] and t["due"] < today.isoformat()]
        if overdue and d0 == today:
            out.append("\nOverdue: " + "; ".join(t["title"] for t in overdue[:5]))
        return "\n".join(out)

    def _calendar(self, start, end) -> list[tuple[dt.datetime, str]]:
        try:
            from .calendar_skill import events_between, load_ics, sources
            out = []
            for src in sources(self.ctx.config):
                for e in events_between(load_ics(src), start, end):
                    when = "all day" if e["all_day"] else f"{e['start']:%H:%M}"
                    out.append((e["start"], f"{when}  {e['title']} (calendar)"))
            return out
        except Exception:
            return []


class ListDeadlines(Skill):
    name = "list_deadlines"
    description = "List upcoming and overdue deadlines (schedule deadlines/exams and tasks with due dates) with how long is left."
    keywords = "deadlines due when is due upcoming overdue how long left submit assignment exam countdown"
    parameters = {"type": "object", "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30}}}

    def run(self, days: int = 30) -> str:
        now = dt.datetime.now().astimezone()
        rows = []
        for o in schedule(self.ctx.memory).agenda(now - dt.timedelta(days=7), now + dt.timedelta(days=days)):
            if o["kind"] in ("deadline", "exam"):
                rows.append((o["occ_start"], f"{o['title']} [{o['kind']}] {o['occ_start']:%a %d %b %H:%M}  #{o['id']}"))
        for t in personal(self.ctx.memory).list_tasks("open"):
            if t["due"]:
                due = day_bounds(dt.date.fromisoformat(t["due"]))[1]
                if due <= now + dt.timedelta(days=days):
                    rows.append((due, f"{t['title']} [task] {due:%a %d %b}  (task {t['id']})"))
        if not rows:
            return f"No deadlines in the next {days} days."
        rows.sort(key=lambda r: r[0])
        return "\n".join(("OVERDUE " if when < now else "") + f"{line}  ({humanize_delta(when, now)})" for when, line in rows)


class UpdateScheduleItem(Skill):
    name = "update_schedule_item"
    description = "Change a schedule item (by #id): reschedule it, rename, change location, notes, repetition or warnings."
    keywords = "reschedule move postpone change update schedule deadline extended shift time"
    parameters = {
        "type": "object",
        "properties": {
            "item_id": {"type": "integer"}, "title": {"type": "string"}, "when": {"type": "string"}, "end": {"type": "string"},
            "location": {"type": "string"}, "notes": {"type": "string"}, "recurrence": {"type": "string", "enum": RECURRENCES},
            "remind_minutes_before": {"type": "array", "items": {"type": "integer", "minimum": 0}},
        },
        "required": ["item_id"],
    }

    def run(self, item_id: int, title: str | None = None, when: str | None = None, end: str | None = None,
            location: str | None = None, notes: str | None = None, recurrence: str | None = None,
            remind_minutes_before: list[int] | None = None) -> str:
        st = schedule(self.ctx.memory)
        item = st.get(item_id)
        if not item:
            raise SkillError(f"no schedule item #{item_id}")
        fields: dict = {"title": title, "location": location, "notes": notes, "recurrence": recurrence, "remind": remind_minutes_before}
        old_start = dt.datetime.fromisoformat(item["start"]).astimezone()
        old_end = dt.datetime.fromisoformat(item["end"]).astimezone() if item["end"] else None
        if when:
            w = _when(self.ctx, when)
            start = w.at if w.has_time else w.at.replace(hour=old_start.hour, minute=old_start.minute)
            if not w.has_date:
                start = dt.datetime.combine(old_start.date(), w.at.timetz())
            fields["start"] = start
            if old_end and not end:
                fields["end"] = start + (old_end - old_start)
        if end:
            e = _when(self.ctx, end, "end time")
            base = fields.get("start", old_start)
            fields["end"] = e.at if e.has_date else dt.datetime.combine(base.date(), e.at.timetz())
        st.update(item_id, **fields)
        it = st.get(item_id)
        s = dt.datetime.fromisoformat(it["start"]).astimezone()
        return f"Updated #{item_id}: {it['title']} now {s:%A %d %B %H:%M} ({humanize_delta(s)}). Warnings re-armed."


class DeleteScheduleItem(Skill):
    name = "delete_schedule_item"
    description = "Remove an item from the user's schedule by #id (cancelled class, finished deadline, etc.)."
    keywords = "cancel remove delete schedule item cancelled done"
    parameters = {"type": "object", "properties": {"item_id": {"type": "integer"}}, "required": ["item_id"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        it = schedule(self.ctx.memory).get(args.get("item_id", -1)) if self.ctx.memory else None
        return f"remove '{it['title']}' ({it['start'][:16].replace('T', ' ')}) from your schedule" if it else f"remove schedule item #{args.get('item_id')}"

    def run(self, item_id: int) -> str:
        if not schedule(self.ctx.memory).delete(item_id):
            raise SkillError(f"no schedule item #{item_id}")
        return f"Removed #{item_id} from the schedule."


class FindFreeTime(Skill):
    name = "find_free_time"
    description = "Find the user's free time slots on a day (between working hours), around their schedule and calendar."
    keywords = "free time available slot when am I free gap open time book fit in"
    parameters = {
        "type": "object",
        "properties": {
            "date": {"type": "string", "default": "today"},
            "min_minutes": {"type": "integer", "minimum": 10, "default": 30},
            "day_start": {"type": "string", "default": "08:00"},
            "day_end": {"type": "string", "default": "20:00"},
        },
    }

    def run(self, date: str = "today", min_minutes: int = 30, day_start: str = "08:00", day_end: str = "20:00") -> str:
        d = _when(self.ctx, date, "date").at.date()
        tz = dt.datetime.now().astimezone().tzinfo
        try:
            lo = dt.datetime.combine(d, dt.time.fromisoformat(day_start), tzinfo=tz)
            hi = dt.datetime.combine(d, dt.time.fromisoformat(day_end), tzinfo=tz)
        except ValueError as e:
            raise SkillError("day_start/day_end must be HH:MM") from e
        busy = [(o["occ_start"], o["occ_end"], o["title"]) for o in schedule(self.ctx.memory).agenda(lo, hi)
                if o["kind"] not in POINT_IN_TIME | FLEXIBLE and not o["all_day"] and o["occ_end"] > o["occ_start"]]
        busy += [(w, w + dt.timedelta(minutes=60), line) for w, line in ListSchedule(self.ctx)._calendar(lo, hi) if "all day" not in line]
        now = dt.datetime.now().astimezone()
        cursor = max(lo, now) if d == now.date() else lo
        free = []
        for s, e, _ in sorted(busy):
            if s - cursor >= dt.timedelta(minutes=min_minutes):
                free.append((cursor, s))
            cursor = max(cursor, e)
        if hi - cursor >= dt.timedelta(minutes=min_minutes):
            free.append((cursor, hi))
        if not free:
            return f"No free slots of {min_minutes}+ minutes on {d:%A %d %b} between {day_start} and {day_end}."
        fmt = lambda a, b: f"{a:%H:%M}-{b:%H:%M} ({int((b - a).total_seconds() // 60)} min)"
        return f"Free on {d:%A %d %b}: " + ", ".join(fmt(a, b) for a, b in free) + (
            "\nBusy: " + "; ".join(f"{t} {s:%H:%M}-{e:%H:%M}" for s, e, t in sorted(busy)) if busy else "")


class ScheduleFollowup(Skill):
    name = "schedule_followup"
    description = ("Plan to check in with the user later, e.g. after they mention an interview, exam, trip or big decision: "
                   "'How did the interview go?' the day after. Jarvis will ask it at that time on its own.")
    keywords = "follow up check in later ask how did it go remind me to ask"
    parameters = {
        "type": "object",
        "properties": {"question": {"type": "string"}, "when": {"type": "string"}, "context": {"type": "string", "default": ""}},
        "required": ["question", "when"],
    }

    def run(self, question: str, when: str, context: str = "") -> str:
        w = _when(self.ctx, when)
        at = w.at if w.has_time else w.at.replace(hour=18, minute=0)
        fid = schedule(self.ctx.memory).add_followup(question, at, context)
        return f"I'll ask \"{question}\" on {at:%a %d %b around %H:%M} (follow-up #{fid})."


class ListFollowups(Skill):
    name = "list_followups"
    description = "Show the check-in questions Jarvis plans to ask the user later."
    keywords = "follow ups check ins planned questions later"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        fs = schedule(self.ctx.memory).followups("pending")
        return "\n".join(f"#{f['id']} {f['due'][:16].replace('T', ' ')}: {f['question']}" for f in fs) or "No follow-ups planned."
