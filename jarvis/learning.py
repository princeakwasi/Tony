"""Turn extracted schedule items and follow-ups into stored memory, deduplicated, and report what was captured
so the user can correct mistakes."""
from __future__ import annotations

import datetime as dt
import logging

from jarvis.memory.schedule import KINDS, POINT_IN_TIME, RECURRENCES, schedule
from jarvis.timeparse import TimeParseError, parse_when

log = logging.getLogger(__name__)


def capture_schedule(memory, mem: dict) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    st = schedule(memory)
    now = dt.datetime.now().astimezone()
    for s in mem.get("schedule", []):
        try:
            w = parse_when(str(s["when"]), now)
        except TimeParseError:
            continue
        kind = s.get("kind") if s.get("kind") in KINDS else "event"
        start, all_day = w.at, not w.has_time
        if kind in POINT_IN_TIME and not w.has_time:
            start, all_day = start.replace(hour=23, minute=59), False
        if start < now - dt.timedelta(hours=1):
            continue  # past things aren't commitments to track
        if st.find_similar(s["title"], start.date()):
            continue
        rec = s.get("recurrence") if s.get("recurrence") in RECURRENCES else "none"
        end = start + dt.timedelta(hours=1) if (w.has_time and kind not in POINT_IN_TIME) else None
        iid = st.add(str(s["title"])[:120], start, kind, end, all_day, rec, source="auto")
        events.append(("scheduled", {"id": iid, "title": s["title"], "kind": kind, "start": start, "all_day": all_day}))
    for f in mem.get("followups", []):
        try:
            w = parse_when(str(f["when"]), now)
        except TimeParseError:
            continue
        at = w.at if w.has_time else w.at.replace(hour=18, minute=0)
        if at < now:
            continue
        fid = st.add_followup(str(f["question"])[:300], at, context="auto")
        events.append(("followup", {"id": fid, "question": f["question"], "due": at}))
    return events
