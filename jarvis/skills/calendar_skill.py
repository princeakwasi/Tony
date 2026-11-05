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
        srcs = sources(self.ctx.config)
        if not srcs:
            raise SkillError("no calendar configured: set JARVIS_ICS_URLS to your calendar's secret iCal URL (see README)")
        tz = dt.datetime.now().astimezone().tzinfo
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
