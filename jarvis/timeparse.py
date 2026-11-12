"""Natural date/time parsing for schedules, deadlines and reminders.

Understands: ISO ("2026-11-20 17:00"), "today/tonight/tomorrow/day after tomorrow", weekdays ("friday",
"this fri", "next monday"), "in 3 days / 2 weeks / 45 minutes", "20 Nov", "November 20th 2026", "20/11/2026"
(day-first by default, as in Ghana/UK), "end of the month/week", "next week", and times ("5pm", "5:30 pm",
"17:00", "at 9", "noon", "midnight", "morning", "evening")."""
from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass

WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tues": 1, "tue": 1, "wednesday": 2, "wed": 2, "thursday": 3,
            "thurs": 3, "thur": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
MONTHS = {**{m.lower(): i for i, m in enumerate(calendar.month_name) if m},
          **{m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}, "sept": 9}
DAY_PARTS = {"noon": (12, 0), "midday": (12, 0), "midnight": (23, 59), "morning": (9, 0), "afternoon": (15, 0),
             "evening": (19, 0), "tonight": (20, 0), "night": (20, 0), "end of day": (23, 59), "eod": (23, 59)}
HOLIDAYS = {r"\bchristmas eve\b": (12, 24), r"\b(christmas|xmas)( day)?\b": (12, 25), r"\bboxing day\b": (12, 26),
            r"\bnew year'?s eve\b": (12, 31), r"\bnew year'?s?( day)?\b": (1, 1)}
NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "half an": 0.5}

_WD = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_MO = "|".join(sorted(MONTHS, key=len, reverse=True))
_NUM = r"\d+(?:\.\d+)?|" + "|".join(sorted(NUM_WORDS, key=len, reverse=True))


class TimeParseError(ValueError):
    pass


@dataclass
class When:
    at: dt.datetime   # timezone-aware, local
    has_time: bool
    has_date: bool
    warning: str = ""  # e.g. the weekday doesn't match the date: the caller should confirm with the user

    def describe(self) -> str:
        return self.at.strftime("%a %d %b %Y") + (self.at.strftime(" %H:%M") if self.has_time else "")


def _num(s: str) -> float:
    s = s.strip()
    return float(s) if re.fullmatch(r"\d+(?:\.\d+)?", s) else NUM_WORDS[s]


def _add_months(d: dt.date, n: int) -> dt.date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def _find_date(s: str, today: dt.date, day_first: bool) -> tuple[dt.date | None, str]:
    """Returns (date, string with the date phrase removed)."""
    def cut(m):
        return s[: m.start()] + " " + s[m.end():]

    if m := re.search(r"\bday after tomorrow\b", s):
        return today + dt.timedelta(days=2), cut(m)
    if m := re.search(r"\b(tomorrow|tmrw|tmr)\b", s):
        return today + dt.timedelta(days=1), cut(m)
    if m := re.search(r"\b(today|tonight)\b", s):
        return today, s if m.group(1) == "tonight" else cut(m)  # keep 'tonight' for the time part
    if m := re.search(r"\byesterday\b", s):
        return today - dt.timedelta(days=1), cut(m)
    if m := re.search(r"\bend of (?:the )?month\b", s):
        return today.replace(day=calendar.monthrange(today.year, today.month)[1]), cut(m)
    if m := re.search(r"\bend of (?:the )?week\b", s):
        return today + dt.timedelta(days=(4 - today.weekday()) % 7), cut(m)  # Friday
    for pat, (mo, dd) in HOLIDAYS.items():
        if m := re.search(pat, s):
            return _ymd(None, mo, dd, today), cut(m)
    if m := re.search(r"\bnext month\b", s):
        return _add_months(today.replace(day=1), 1), cut(m)
    if m := re.search(r"\b(?:this |the |next )?weekend\b", s):
        delta = (5 - today.weekday()) % 7
        if "next" in m.group(0) and today.weekday() + delta <= 6:
            delta += 7
        return today + dt.timedelta(days=delta), cut(m)
    if m := re.search(r"\bnext week\b", s):
        return today + dt.timedelta(days=7 - today.weekday()), cut(m)       # next Monday
    if m := re.search(rf"\bin\s+({_NUM})\s*(day|week|month|year)s?\b", s):
        n, unit = _num(m.group(1)), m.group(2)
        if unit == "day":
            return today + dt.timedelta(days=int(n)), cut(m)
        if unit == "week":
            return today + dt.timedelta(weeks=n), cut(m)
        return _add_months(today, int(n) * (12 if unit == "year" else 1)), cut(m)
    if m := re.search(rf"\b(\d{{1,2}})\s+({_MO})\.?(?:\s+(\d{{4}}))?\b", s):
        return _ymd(int(m.group(3)) if m.group(3) else None, MONTHS[m.group(2)], int(m.group(1)), today), cut(m)
    if m := re.search(rf"\b({_MO})\.?\s+(\d{{1,2}})(?:\s+(\d{{4}}))?\b", s):
        return _ymd(int(m.group(3)) if m.group(3) else None, MONTHS[m.group(1)], int(m.group(2)), today), cut(m)
    m = re.search(r"(?<!at )\b(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?\b(?!\s*(?:am|pm|a\.m|p\.m|h\b))", s)
    if m and m.group(0).count(".") == 1 and not m.group(3) and int(m.group(2)) > 12 and int(m.group(1)) <= 23 \
            and int(m.group(2)) <= 59:
        m = None                                         # "20.30" is half past eight, not a date
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        day, month = (a, b) if day_first else (b, a)
        year = int(m.group(3)) if m.group(3) else None
        if year is not None and year < 100:
            year += 2000
        return _ymd(year, month, day, today), cut(m)
    if m := re.search(rf"\b(?:(this|next|coming)\s+)?({_WD})\b", s):
        target = WEEKDAYS[m.group(2)]
        delta = (target - today.weekday()) % 7
        if m.group(1) == "next":
            if delta == 0:
                delta = 7
            elif today.weekday() + delta <= 6:  # still this week -> the one after
                delta += 7
        elif m.group(1) == "coming" and delta == 0:
            delta = 7
        return today + dt.timedelta(days=delta), cut(m)
    return None, s


def _ymd(year: int | None, month: int, day: int, today: dt.date) -> dt.date:
    try:
        d = dt.date(year or today.year, month, day)
    except ValueError as e:
        raise TimeParseError(f"no such date: {day}/{month}") from e
    if year is None and d < today:
        d = d.replace(year=d.year + 1)
    return d


def _find_time(s: str) -> tuple[int, int] | None:
    if m := re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", s):
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        pm = m.group(3).startswith("p")
        if not 1 <= h <= 12:
            raise TimeParseError(f"bad time: {m.group(0)}")
        return (h % 12 + (12 if pm else 0), mi)
    evening = re.search(r"\b(tonight|evening|night)\b", s)
    if m := re.search(r"\b([01]?\d|2[0-3])[:h.]([0-5]\d)\b", s):
        h = int(m.group(1))
        return (h + 12 if evening and 1 <= h <= 11 else h), int(m.group(2))
    if m := re.search(r"\bat\s+(\d{1,2})\b(?!\s*[/.]\d)", s):
        h = int(m.group(1))
        if h > 23:
            return None
        if evening and 1 <= h <= 11:
            return (h + 12, 0)                         # "tonight at 9" is 9pm
        return (h + 12 if 1 <= h <= 6 else h, 0)  # "at 3" means 3pm; "at 9" means 9am
    for word in sorted(DAY_PARTS, key=len, reverse=True):
        if re.search(rf"\b{word}\b", s):
            return DAY_PARTS[word]
    return None


def parse_when(text: str, now: dt.datetime | None = None, day_first: bool = True, prefer_future: bool = True) -> When:
    now = now or dt.datetime.now().astimezone()
    tz = now.tzinfo
    s = " " + re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text.strip().lower()).replace(",", " ") + " "
    s = re.sub(r"\s+", " ", s)

    iso = re.fullmatch(r"\s*(\d{4}-\d{2}-\d{2})(?:[ t](\d{1,2}):(\d{2})(?::\d{2})?)?(z|[+-]\d{2}:?\d{2})?\s*", s)
    if iso:
        d = dt.date.fromisoformat(iso.group(1))
        if iso.group(2):
            at = dt.datetime.combine(d, dt.time(int(iso.group(2)), int(iso.group(3))))
            if iso.group(4):
                return When(dt.datetime.fromisoformat(text.strip().replace("z", "+00:00").replace("Z", "+00:00")).astimezone(tz), True, True)
            return When(at.replace(tzinfo=tz), True, True)
        return When(dt.datetime.combine(d, dt.time(0, 0), tzinfo=tz), False, True)

    if m := re.search(rf"\bin\s+({_NUM})\s*(minute|min|hour|hr)s?\b", s):
        n = _num(m.group(1))
        delta = dt.timedelta(minutes=n) if m.group(2).startswith("m") else dt.timedelta(hours=n)
        return When((now + delta).replace(second=0, microsecond=0), True, True)

    if re.search(r"\blater( today| on)?\b", s) and not re.search(r"\d|\b(tomorrow|tmrw|week|month)\b", s):
        return When((now + dt.timedelta(hours=3)).replace(minute=0, second=0, microsecond=0), True, True)

    date, rest = _find_date(s, now.date(), day_first)
    warning = ""
    leftover_wd = re.search(rf"\b({_WD})\b", rest)  # a weekday next to an explicit date
    if date is not None and leftover_wd and WEEKDAYS[leftover_wd.group(1)] != date.weekday():
        warning = f"you said {leftover_wd.group(1).title()}, but {date:%d %b %Y} is a {date:%A}"
    tm = _find_time(rest)
    if date is not None and tm is None:                 # "sunday 8": a lone hour next to the day
        if m := re.fullmatch(r"\s*(?:at|by|on|from|around)?\s*(\d{1,2})\s*", re.sub(rf"\b({_WD})\b", " ", rest)):
            h = int(m.group(1))
            if 1 <= h <= 23:
                tm = (h + 12 if 1 <= h <= 6 else h, 0)
    if date is None and tm is None:
        raise TimeParseError(f"couldn't understand the date/time '{text}'")
    if date is None:  # time only: today, or tomorrow if that time has passed
        at = now.replace(hour=tm[0], minute=tm[1], second=0, microsecond=0)
        if prefer_future and at <= now:
            at += dt.timedelta(days=1)
        return When(at, True, False)
    at = dt.datetime.combine(date, dt.time(*(tm or (0, 0))), tzinfo=tz)
    # date came from a bare weekday ("thursday 10am"), not an explicit date that merely mentions one
    weekday_only = (re.search(rf"\b({_WD})\b", s) and not leftover_wd and not re.search(r"\b(next|this|coming)\b", s)
                    and not re.search(rf"\d{{1,2}}\s+({_MO})|({_MO})\.?\s+\d|\d[/.]\d", s))
    if prefer_future and tm and weekday_only and not warning and at <= now:
        at += dt.timedelta(days=7)
    return When(at, tm is not None, True, warning)


def humanize_delta(target: dt.datetime, now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now().astimezone()
    secs = (target - now).total_seconds()
    past, secs = secs < 0, round(abs(secs) / 60) * 60  # nearest minute: stored times have no seconds
    if secs >= 2 * 86400:  # beyond 2 days, minutes are noise: round to the nearest hour
        secs = round(secs / 3600) * 3600
    d, rem = divmod(int(secs), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d >= 2:
        s = f"{d} days" + (f" {h}h" if d < 7 and h else "")
    elif d == 1:
        s = f"1 day {h}h" if h else "1 day"
    elif h:
        s = f"{h}h {m}m" if m and h < 6 else f"{h}h"
    else:
        s = f"{max(m, 1)} min"
    return f"{s} ago" if past else f"in {s}"
