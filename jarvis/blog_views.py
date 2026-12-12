"""How many views the blog has had TODAY, counted by Tony himself. Blogger's API has no "today" (only 7 days, 30 days
and all time), and the Blogger stats page needs his Edge window signed in. So he notes Blogger's all-time total every
20 minutes and just after midnight: today's views = the total now minus the total at the start of the day."""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

KEY = "blog:views_readings"
EVERY = 20 * 60          # how often the total is noted while Tony runs
KEEP_DAYS = 9
SLACK = 45 * 60          # a reading this close to midnight counts as "the total at midnight"
FRESH = 10 * 60          # a first reading younger than this has nothing to count yet
_lock = threading.Lock()


def readings(memory) -> list[tuple[float, int]]:
    try:
        raw = json.loads(memory.kv_get(KEY, "[]") or "[]")
        return sorted((float(t), int(n)) for t, n in raw)
    except (ValueError, TypeError, AttributeError):
        return []


def record(memory, total: int, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        rs = [r for r in readings(memory) if now - r[0] < KEEP_DAYS * 86400]
        if rs and now - rs[-1][0] < 60 and rs[-1][1] == total:
            return
        rs.append((now, int(total)))
        memory.kv_set(KEY, json.dumps(rs[-600:]))


def all_time(ctx) -> int:
    """Blogger's all-time view total (raises SkillError when Blogger can't be asked)."""
    from jarvis.skills.base import SkillError
    from jarvis.skills.blog import blogger_request
    pv = blogger_request(ctx, "GET", "/pageviews", params=[("range", "all")])
    for c in pv.get("counts", []):
        if c.get("timeRange") == "ALL_TIME":
            return int(c["count"])
    raise SkillError("Blogger didn't give an all-time total")


def note(ctx) -> int | None:
    """Ask Blogger for the total and keep it as a reading. None if Blogger couldn't be asked."""
    try:
        total = all_time(ctx)
    except Exception as e:  # noqa: BLE001 - no reading this time; the next one will do
        log.info("blog views: couldn't read Blogger's total: %s", e)
        return None
    record(ctx.memory, total)
    return total


def _midnight(day: dt.date) -> float:
    return dt.datetime.combine(day, dt.time()).astimezone().timestamp()


def _near(rs: list[tuple[float, int]], ts: float) -> tuple[float, int] | None:
    close = [r for r in rs if abs(r[0] - ts) <= SLACK]
    return min(close, key=lambda r: abs(r[0] - ts)) if close else None


def today(rs: list[tuple[float, int]], total_now: int, now: float | None = None) -> dict | None:
    """{"count", "since" (timestamp), "exact" (counted from midnight), "from_yesterday"} or None (nothing to count from)."""
    now = time.time() if now is None else now
    start = _midnight(dt.datetime.fromtimestamp(now).date())
    base = _near([r for r in rs if r[0] <= now], start)
    if base:
        return {"count": max(0, total_now - base[1]), "since": start, "exact": True, "from_yesterday": False}
    first = next((r for r in rs if start < r[0] <= now - FRESH), None)   # one taken just now counts nothing yet
    if first:
        return {"count": max(0, total_now - first[1]), "since": first[0], "exact": False, "from_yesterday": False}
    before = [r for r in rs if r[0] <= start]
    if before:
        return {"count": max(0, total_now - before[-1][1]), "since": before[-1][0], "exact": False, "from_yesterday": True}
    return None


def yesterday(rs: list[tuple[float, int]], now: float | None = None) -> int | None:
    now = time.time() if now is None else now
    d = dt.datetime.fromtimestamp(now).date()
    a, b = _near(rs, _midnight(d - dt.timedelta(days=1))), _near(rs, _midnight(d))
    return max(0, b[1] - a[1]) if a and b else None


def _clock(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%H:%M")


def say_today(t: dict | None, total_now: int) -> str:
    if t is None:
        return (f"I've only just started counting today's views (the blog's total is {total_now:,} now), so I can't "
                "split out today yet: ask me again in a while.")
    n = f"{t['count']:,} view{'s' if t['count'] != 1 else ''}"
    if t["exact"]:
        return f"Today so far: {n}."
    if t["from_yesterday"]:
        return (f"Since {_clock(t['since'])} yesterday: {n}. I wasn't running at midnight, so that includes yesterday "
                "evening.")
    return (f"Since {_clock(t['since'])} today: {n}. I wasn't running at midnight, so views before "
            f"{_clock(t['since'])} aren't in that.")


def report(ctx) -> tuple[str, dict | None, int]:
    """(the answer in words, today's count details, the all-time total). Raises SkillError if Blogger can't be asked."""
    total = all_time(ctx)
    record(ctx.memory, total)
    rs = readings(ctx.memory)
    t = today(rs, total)
    y = yesterday(rs)
    text = say_today(t, total) + (f" Yesterday: {y:,}." if y is not None else "") + f" All time: {total:,}."
    return text, t, total


class Counter:
    """Notes the total every 20 minutes and just after midnight while Tony runs."""

    def __init__(self, ctx_fn, every: float = EVERY):
        self.ctx_fn, self.every = ctx_fn, every
        self._stop = threading.Event()

    def _wait(self) -> float:
        now = dt.datetime.now()
        to_midnight = (dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time()) - now).total_seconds() + 90
        return max(30.0, min(self.every, to_midnight))

    def start(self) -> None:
        def loop() -> None:
            if self._stop.wait(60):          # let start-up finish first
                return
            while True:
                try:
                    ctx = self.ctx_fn()
                    if ((ctx.config or {}).get("blog") or {}).get("blogger_blog_id"):
                        note(ctx)
                except Exception:
                    log.exception("blog views: noting the total failed")
                if self._stop.wait(self._wait()):
                    return
        threading.Thread(target=loop, daemon=True, name="blog-views").start()

    def stop(self) -> None:
        self._stop.set()


def counted_line(ctx, total: Any) -> str:
    """For blog_stats: today's views as Tony counted them, from the all-time total it just read."""
    try:
        total = int(total)
    except (TypeError, ValueError):
        return ""
    record(ctx.memory, total)
    return "Counted by me from Blogger's total: " + say_today(today(readings(ctx.memory), total), total)
