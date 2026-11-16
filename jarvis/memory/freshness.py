"""Remembered facts that go out of date.

'His AdSense is under review', 'the laptop costs GH₵ 6,500', 'he works Tuesday and Friday this week': true when Tony
noted them, maybe not now. Facts about lasting things (names, family, preferences) never expire. A fact about a
price, a status, a schedule or 'this week' is marked once it's old, so Tony re-checks it with a tool (or says how
old it is) instead of repeating it as still true. The weekly review also asks the user about the oldest ones.
"""
from __future__ import annotations

import datetime as dt
import re

# about something that changes by itself
VOLATILE = re.compile(
    r"\b(price[sd]?|costs?|cedis?|ghs|gh₵|usd|dollars?|\$\s?\d|₵\s?\d|pays?|salary|rent|fee[s]?|balance|credits?|"
    r"status|pending|waiting|under review|in review|approved?|rejected|applied|application|interview|"
    r"schedule[d]?|shifts?|rota|roster|appointment|deadline|due|exam[s]?|timetable|"
    r"views?|viewers|visitors|followers|subscribers|earnings?|rank(ed|ing)?|version|"
    r"stock|available|sold out|deliver(y|ed)|order(ed)?|booking|ticket)\b", re.I)
# about a moment: stale within days
MOMENT = re.compile(r"\b(today|tonight|tomorrow|yesterday|this (week|weekend|month|morning|evening)|next (week|month)|"
                    r"currently|right now|at the moment|for now|these days|lately|recently|soon)\b", re.I)

STALE_DAYS, MOMENT_DAYS = 14, 3


def age_days(updated: str, now: dt.datetime | None = None) -> float | None:
    try:
        t = dt.datetime.fromisoformat(str(updated))
    except (TypeError, ValueError):
        return None
    now = now or dt.datetime.now().astimezone()
    if t.tzinfo is None:
        t = t.astimezone()
    return max(0.0, (now - t).total_seconds() / 86400)


def stale(text: str, updated: str, now: dt.datetime | None = None, stale_days: int = STALE_DAYS) -> int:
    """-> how many days old, if this fact is the kind that changes AND it's old enough to doubt; else 0."""
    age = age_days(updated, now)
    if age is None:
        return 0
    if MOMENT.search(text or "") and age >= MOMENT_DAYS:
        return int(age)
    if VOLATILE.search(text or "") and age >= stale_days:
        return int(age)
    return 0


def note(text: str, updated: str, now: dt.datetime | None = None) -> str:
    """What's added to an old changeable fact in Tony's prompt."""
    days = stale(text, updated, now)
    if not days:
        return ""
    return (f" [noted {days} days ago: this may have changed. Re-check with a tool before relying on it, or say it's "
            f"from {days} days ago]")


def oldest(facts: list[dict], now: dt.datetime | None = None, limit: int = 5, min_days: int = 30) -> list[dict]:
    """The changeable facts that are oldest, for the weekly 'still true?' question. -> [{"id","text","days"}]"""
    out = []
    for f in facts:
        days = stale(f.get("text", ""), f.get("updated", ""), now, stale_days=min_days)
        if days >= min_days or (days and MOMENT.search(f.get("text", "")) and days >= 7):
            out.append({"id": f.get("id"), "text": f.get("text", ""), "days": days})
    out.sort(key=lambda x: -x["days"])
    return out[:limit]
