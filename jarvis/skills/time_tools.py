"""Time zones and date arithmetic (offline)."""
from __future__ import annotations

import datetime as dt
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from .base import Skill, SkillError

ALIASES = {"uk": "Europe/London", "london": "Europe/London", "nyc": "America/New_York", "new york": "America/New_York",
           "la": "America/Los_Angeles", "san francisco": "America/Los_Angeles", "india": "Asia/Kolkata",
           "delhi": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "beijing": "Asia/Shanghai", "china": "Asia/Shanghai",
           "ghana": "Africa/Accra", "nigeria": "Africa/Lagos", "kenya": "Africa/Nairobi", "japan": "Asia/Tokyo",
           "utc": "UTC", "gmt": "UTC"}


@lru_cache(maxsize=1)
def _zones() -> dict[str, str]:
    return {z.rsplit("/", 1)[-1].replace("_", " ").lower(): z for z in available_timezones()}


def find_zone(place: str) -> ZoneInfo:
    key = place.strip().lower()
    for cand in (ALIASES.get(key), place.strip(), _zones().get(key)):
        if cand:
            try:
                return ZoneInfo(cand)
            except (ZoneInfoNotFoundError, ValueError):
                pass
    try:  # any city in the world: geocode it (needs network)
        from .weather import geocode
        tz = geocode(place).get("timezone")
        if tz:
            return ZoneInfo(tz)
    except Exception:
        pass
    raise SkillError(f"don't know the time zone for '{place}'; try a major city or an IANA name like Africa/Accra")


class WorldClock(Skill):
    name = "world_clock"
    keywords = "time zone timezone clock night morning what time is it now right abroad city country local"
    description = "Current local time in another city or country, and the time difference from here."
    triggers = r"\btime\b.*\b(in|at)\b|\btime ?zones?\b|\bclock\b|\bwhat(?:'s| is) the time\b|\bwhat time\b"
    parameters = {"type": "object", "properties": {"place": {"type": "string"}}, "required": ["place"]}

    def run(self, place: str) -> str:
        tz = find_zone(place)
        there = dt.datetime.now(tz)
        here = dt.datetime.now().astimezone()
        diff = (there.utcoffset() - here.utcoffset()).total_seconds() / 3600
        rel = "same time as here" if diff == 0 else f"{abs(diff):g}h {'ahead of' if diff > 0 else 'behind'} you"
        return f"{place}: {there:%A %H:%M} ({tz.key}, {rel})"


def _parse_date(s: str, name: str) -> dt.date:
    s = (s or "").strip().lower()
    today = dt.date.today()
    if s in {"", "today", "now"}:
        return today
    if s == "tomorrow":
        return today + dt.timedelta(days=1)
    if s == "yesterday":
        return today - dt.timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %B %Y", "%d %b %Y", "%B %d %Y", "%B %d, %Y"):
        try:
            return dt.datetime.strptime(s.title() if "%B" in fmt or "%b" in fmt else s, fmt).date()
        except ValueError:
            continue
    from jarvis.timeparse import TimeParseError, parse_when
    try:  # natural language: "next friday", "20 nov", "in 3 days", "end of the month"
        return parse_when(s).at.date()
    except TimeParseError:
        raise SkillError(f"can't read {name} '{s}'; use YYYY-MM-DD") from None


class DateCalc(Skill):
    name = "date_calc"
    keywords = "days until since date calendar weekday birthday deadline"
    description = ("Date arithmetic: days between two dates (diff), a date plus/minus N days (add), or the weekday of a date (weekday). "
                   "Use for 'how many days until', 'what date is 90 days from now', 'what day was'.")
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["diff", "add", "weekday"]},
            "date": {"type": "string", "description": "YYYY-MM-DD or 'today'", "default": "today"},
            "other_date": {"type": "string", "description": "second date for diff"},
            "days": {"type": "integer", "description": "days to add (negative to subtract)"},
        },
        "required": ["action"],
    }

    def run(self, action: str, date: str = "today", other_date: str = "", days: int | None = None) -> str:
        d1 = _parse_date(date, "date")
        if action == "weekday":
            return f"{d1:%Y-%m-%d} is a {d1:%A}"
        if action == "add":
            if days is None:
                raise SkillError("'add' needs days")
            r = d1 + dt.timedelta(days=days)
            return f"{d1:%Y-%m-%d} {'+' if days >= 0 else '-'} {abs(days)} days = {r:%A %Y-%m-%d}"
        if not other_date:
            raise SkillError("'diff' needs other_date")
        d2 = _parse_date(other_date, "other_date")
        n = (d2 - d1).days
        weeks, rem = divmod(abs(n), 7)
        note = "" if n >= 0 else f" ({d2:%Y-%m-%d} is in the past relative to {d1:%Y-%m-%d})"
        return f"{abs(n)} days ({weeks} weeks {rem} days) between {d1:%Y-%m-%d} and {d2:%Y-%m-%d}{note}"
