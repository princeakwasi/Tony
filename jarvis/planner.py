"""Deterministic day scheduler: places the user's priorities into the free gaps around fixed commitments.
The LLM only turns the user's words into items; placement is pure code, so it never double-books."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field


@dataclass
class Item:
    title: str
    minutes: int = 60
    priority: int = 3          # 1 = most important
    at: dt.datetime | None = None   # user-specified start time
    order: int = 0


@dataclass
class PlanResult:
    placed: list[dict] = field(default_factory=list)    # {title, start, end, priority, fixed}
    unplaced: list[Item] = field(default_factory=list)
    clashes: list[str] = field(default_factory=list)


def round_up(t: dt.datetime, minutes: int = 15) -> dt.datetime:
    t = t.replace(second=0, microsecond=0)
    extra = (-t.minute) % minutes
    return t + dt.timedelta(minutes=extra)


def _merge(busy: list[tuple[dt.datetime, dt.datetime]]) -> list[tuple[dt.datetime, dt.datetime]]:
    out: list[list[dt.datetime]] = []
    for s, e in sorted(busy):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def place(items: list[Item], busy: list[tuple[dt.datetime, dt.datetime, str]], day_start: dt.datetime,
          day_end: dt.datetime, now: dt.datetime | None = None, buffer_min: int = 10) -> PlanResult:
    res = PlanResult()
    start = max(day_start, round_up(now)) if now and now.date() == day_start.date() else day_start
    blocked = [(s, e) for s, e, _ in busy]
    buf = dt.timedelta(minutes=buffer_min)

    for it in [i for i in items if i.at]:  # the user's own times win; report clashes instead of moving them
        s, e = it.at, it.at + dt.timedelta(minutes=it.minutes)
        for bs, be, title in busy:
            if bs < e and be > s:
                res.clashes.append(f"{it.title} ({s:%H:%M}) overlaps {title} ({bs:%H:%M}-{be:%H:%M})")
        res.placed.append({"title": it.title, "start": s, "end": e, "priority": it.priority, "fixed": True})
        blocked.append((s, e + buf))

    for it in sorted([i for i in items if not i.at], key=lambda i: (i.priority, i.order)):
        need = dt.timedelta(minutes=it.minutes)
        cursor, slot = start, None
        for bs, be in _merge(blocked) + [(day_end, day_end)]:
            if be <= cursor:
                continue
            if bs - cursor >= need and cursor + need <= day_end:
                slot = cursor
                break
            cursor = max(cursor, be)
        if slot is None:
            res.unplaced.append(it)
            continue
        res.placed.append({"title": it.title, "start": slot, "end": slot + need, "priority": it.priority, "fixed": False})
        blocked.append((slot, slot + need + buf))

    res.placed.sort(key=lambda p: p["start"])
    return res
