"""Read-only calendar from iCal (.ics) feeds: no OAuth needed.

Google Calendar: Settings -> your calendar -> 'Secret address in iCal format'. Treat that URL like a password:
put it in the JARVIS_ICS_URLS env var (comma-separated), or calendar.ics_sources in config.yaml.
Local .ics files also work."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import httpx

from .base import Skill, SkillError


def sources(cfg: dict) -> list[str]:
    env = [s.strip() for s in os.environ.get("JARVIS_ICS_URLS", "").split(",") if s.strip()]
    return env + list(cfg.get("calendar", {}).get("ics_sources", []) or [])


def load_ics(src: str) -> bytes:
    if src.startswith(("http://", "https://", "webcal://")):
        url = src.replace("webcal://", "https://", 1)
        try:
            r = httpx.get(url, timeout=20, follow_redirects=True)
            r.raise_for_status()
            return r.content
        except httpx.HTTPError as e:
            raise SkillError(f"couldn't fetch calendar ({url.split('/')[2]}): {e}") from e
    p = Path(src).expanduser()
    if not p.is_file():
        raise SkillError(f"calendar file not found: {p}")
    return p.read_bytes()


def _as_local(v) -> tuple[dt.datetime, bool]:
    if isinstance(v, dt.datetime):
        return (v.astimezone() if v.tzinfo else v.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)), False
    return dt.datetime.combine(v, dt.time.min).replace(tzinfo=dt.datetime.now().astimezone().tzinfo), True


def events_between(ics: bytes, start: dt.datetime, end: dt.datetime) -> list[dict]:
    import icalendar
    import recurring_ical_events

    cal = icalendar.Calendar.from_ical(ics)
    out = []
    for ev in recurring_ical_events.of(cal).between(start, end):
        s, all_day = _as_local(ev.get("DTSTART").dt)
        e = ev.get("DTEND")
        out.append({
            "start": s, "all_day": all_day,
            "end": _as_local(e.dt)[0] if e else None,
            "title": str(ev.get("SUMMARY", "(no title)")),
            "location": str(ev.get("LOCATION", "") or ""),
        })
    return out


class CalendarEvents(Skill):
    name = "calendar_events"
    description = "List the user's upcoming calendar events, meetings and appointments for today or the next N days."
    keywords = "calendar schedule agenda meetings appointments today tomorrow week busy free"
    parameters = {
        "type": "object",
        "properties": {
            "days": {"type": "integer", "minimum": 1, "maximum": 60, "default": 7},
            "start_date": {"type": "string", "description": "YYYY-MM-DD, default today"},
        },
    }

    def run(self, days: int = 7, start_date: str = "") -> str:
        from jarvis.integrations import gcal
        cfg = self.ctx.config or {}
        tz = dt.datetime.now().astimezone().tzinfo
        if gcal.has_access(cfg):   # the real Google Calendar, through the Google sign-in
            try:
                day0 = dt.date.fromisoformat(start_date) if start_date else dt.date.today()
            except ValueError as e:
                raise SkillError("start_date must be YYYY-MM-DD") from e
            start = dt.datetime.combine(day0, dt.time.min, tzinfo=tz)
            try:
                evs = gcal.list_events(cfg, start, start + dt.timedelta(days=days))
            except gcal.CalendarError as e:
                raise SkillError(str(e)) from e
            if not evs:
                return f"No events in your Google Calendar in the next {days} day(s)."
            lines, cur = [], None
            for e in evs:
                d = e["start"].strftime("%A %d %B")
                if d != cur:
                    lines.append(f"\n{d}")
                    cur = d
                lines.append("- " + gcal.fmt(e))
            return "\n".join(lines).strip()
        srcs = sources(cfg)
        if not srcs:
            raise SkillError("no calendar linked yet: turn on 'Google Calendar API' in your Google Cloud project, then "
                             "run  jarvis google-auth  and allow Calendar")
        try:
            day0 = dt.date.fromisoformat(start_date) if start_date else dt.date.today()
        except ValueError as e:
            raise SkillError("start_date must be YYYY-MM-DD") from e
        start = dt.datetime.combine(day0, dt.time.min, tzinfo=tz)
        end = start + dt.timedelta(days=days)
        events, errors = [], []
        for src in srcs:
            try:
                events += events_between(load_ics(src), start, end)
            except SkillError as e:
                errors.append(str(e))
            except Exception as e:
                errors.append(f"couldn't parse a calendar: {e}")
        if not events and errors:
            raise SkillError("; ".join(errors))
        events.sort(key=lambda e: (e["start"], not e["all_day"]))
        lines, current = [], None
        for e in events:
            day = e["start"].strftime("%A %d %B")
            if day != current:
                lines.append(f"\n{day}")
                current = day
            when = "all day" if e["all_day"] else f"{e['start']:%H:%M}" + (f"–{e['end']:%H:%M}" if e["end"] else "")
            lines.append(f"  {when}  {e['title']}" + (f" @ {e['location']}" if e["location"] else ""))
        out = "\n".join(lines).strip() or f"No events in the {days} days from {day0}."
        return out + (f"\n(warnings: {'; '.join(errors)})" if errors else "")


class AddCalendarEvent(Skill):
    name = "add_calendar_event"
    description = ("Add an event to the user's Google Calendar (meeting, appointment, call, trip, birthday). `when` can be "
                   "natural, e.g. 'Friday 3pm', 'tomorrow at 10', '25 December'. A date without a time makes an all-day event.")
    keywords = "add put calendar event meeting appointment schedule book google calendar"
    triggers = r"\b(put|add|schedule|book|create)\b.*\b(calendar|meeting|appointment)\b|\bon my calendar\b"
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string"}, "when": {"type": "string"},
            "duration_minutes": {"type": "integer", "default": 60},
            "location": {"type": "string", "default": ""}, "notes": {"type": "string", "default": ""},
        },
        "required": ["title", "when"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"add '{args.get('title')}' ({args.get('when')}) to your Google Calendar"

    def run(self, title: str, when: str, duration_minutes: int = 60, location: str = "", notes: str = "") -> str:
        from jarvis.integrations import gcal
        from jarvis.timeparse import parse_when
        cfg = self.ctx.config or {}
        if not gcal.has_access(cfg):
            raise SkillError("Google Calendar isn't linked yet: turn on 'Google Calendar API' in the Google Cloud project, "
                             "then run  jarvis google-auth  and allow Calendar")
        try:
            w = parse_when(when, day_first=str((cfg.get("user") or {}).get("date_order", "DMY")).upper() != "MDY")
        except Exception as e:
            raise SkillError(f"I couldn't understand the time '{when}': say it like 'Friday 3pm' or '25 Dec 10:00'") from e
        try:
            gcal.add_event(cfg, title, w.at, w.at + dt.timedelta(minutes=int(duration_minutes or 60)),
                           all_day=not w.has_time, location=location, description=notes)
        except gcal.CalendarError as e:
            raise SkillError(str(e)) from e
        return f"Added to your Google Calendar: {title}, {w.describe()}" + (f" ({w.warning})" if w.warning else "") + "."


class RemoveCalendarEvent(Skill):
    name = "remove_calendar_event"
    description = "Delete an event from the user's Google Calendar, found by words from its title within the next N days."
    keywords = "remove delete cancel calendar event meeting appointment"
    parameters = {"type": "object", "properties": {"title": {"type": "string"},
                                                   "days": {"type": "integer", "default": 30}}, "required": ["title"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"delete the calendar event matching '{args.get('title')}'"

    def run(self, title: str, days: int = 30) -> str:
        from jarvis.integrations import gcal
        cfg = self.ctx.config or {}
        now = dt.datetime.now().astimezone()
        try:
            evs = gcal.list_events(cfg, now - dt.timedelta(days=1), now + dt.timedelta(days=days))
        except gcal.CalendarError as e:
            raise SkillError(str(e)) from e
        words = [w for w in title.lower().split() if len(w) > 2]
        hits = [e for e in evs if all(w in e["title"].lower() for w in words)]
        if not hits:
            raise SkillError(f"no event matching '{title}' in the next {days} days")
        if len(hits) > 1:
            raise SkillError("several events match; ask which: " + "; ".join(
                f"{e['title']} {e['start']:%a %d %b %H:%M}" for e in hits[:8]))
        gcal.delete_event(cfg, hits[0]["id"])
        return f"Deleted '{hits[0]['title']}' ({hits[0]['start']:%a %d %b %H:%M}) from your Google Calendar."
