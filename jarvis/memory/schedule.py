"""Schedule memory: deadlines, classes, shifts, appointments (with recurrence), per-item reminder offsets,
alert bookkeeping so each warning fires once, and follow-up questions Jarvis should ask later."""
from __future__ import annotations

import calendar
import datetime as dt
import json
from typing import Any, Iterator

from jarvis.llm.embed import stems

from .store import MemoryStore, _now

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedule (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'event', start TEXT NOT NULL, end TEXT,
  all_day INTEGER NOT NULL DEFAULT 0, recurrence TEXT NOT NULL DEFAULT 'none', until TEXT, location TEXT DEFAULT '',
  notes TEXT DEFAULT '', remind TEXT DEFAULT '[]', source TEXT DEFAULT 'manual', active INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS schedule_alerts (item_id INTEGER, occurrence TEXT, offset_min INTEGER, fired TEXT,
  PRIMARY KEY (item_id, occurrence, offset_min));
CREATE TABLE IF NOT EXISTS followups (
  id INTEGER PRIMARY KEY, question TEXT NOT NULL, context TEXT DEFAULT '', due TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', created TEXT NOT NULL);
"""
KINDS = ["deadline", "exam", "class", "meeting", "appointment", "event", "shift", "plan", "other"]
RECURRENCES = ["none", "daily", "weekdays", "weekly", "biweekly", "monthly"]
DEFAULT_REMINDERS = {  # minutes before
    "deadline": [4320, 1440, 180, 0], "exam": [4320, 1440, 120], "meeting": [1440, 30], "appointment": [1440, 60],
    "event": [1440, 60], "class": [30], "shift": [60], "plan": [5], "other": [60],
}
POINT_IN_TIME = {"deadline"}  # no duration; never "busy" for free-time purposes
FLEXIBLE = {"plan"}          # self-planned blocks: movable, so not hard clashes or busy time


def _iso(d: dt.datetime) -> str:
    return d.astimezone().isoformat(timespec="minutes")


def _dt(s: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(s).astimezone() if s else None


def _add_months(d: dt.datetime, n: int) -> dt.datetime:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


class ScheduleStore:
    def __init__(self, memory: MemoryStore):
        self.m = memory
        with memory.lock:
            memory.db.executescript(SCHEMA)
            memory.db.commit()

    def _q(self, sql: str, p: tuple = ()) -> list[dict[str, Any]]:
        with self.m.lock:
            return [dict(r) for r in self.m.db.execute(sql, p).fetchall()]

    def _x(self, sql: str, p: tuple = ()):
        with self.m.lock:
            cur = self.m.db.execute(sql, p)
            self.m.db.commit()
            return cur

    # ---- items ---------------------------------------------------------------
    def add(self, title: str, start: dt.datetime, kind: str = "event", end: dt.datetime | None = None, all_day: bool = False,
            recurrence: str = "none", until: dt.datetime | None = None, location: str = "", notes: str = "",
            remind: list[int] | None = None, source: str = "manual") -> int:
        remind = DEFAULT_REMINDERS.get(kind, [60]) if remind is None else remind
        return self._x(
            "INSERT INTO schedule(title, kind, start, end, all_day, recurrence, until, location, notes, remind, source, created) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (title, kind, _iso(start), _iso(end) if end else None, int(all_day), recurrence, _iso(until) if until else None,
             location, notes, json.dumps(sorted(set(remind), reverse=True)), source, _now())).lastrowid

    def get(self, iid: int) -> dict | None:
        r = self._q("SELECT * FROM schedule WHERE id=? AND active=1", (iid,))
        return r[0] if r else None

    def update(self, iid: int, **f: Any) -> bool:
        f = {k: (_iso(v) if isinstance(v, dt.datetime) else json.dumps(v) if k == "remind" else int(v) if k == "all_day" else v)
             for k, v in f.items() if v is not None}
        if not f:
            return self.get(iid) is not None
        ok = self._x(f"UPDATE schedule SET {', '.join(f'{k}=?' for k in f)} WHERE id=? AND active=1", (*f.values(), iid)).rowcount > 0
        if ok and ("start" in f or "remind" in f):
            self._x("DELETE FROM schedule_alerts WHERE item_id=?", (iid,))  # re-arm warnings for the new time
        return ok

    def delete(self, iid: int) -> bool:
        return self._x("UPDATE schedule SET active=0 WHERE id=? AND active=1", (iid,)).rowcount > 0

    def items(self) -> list[dict]:
        return self._q("SELECT * FROM schedule WHERE active=1 ORDER BY start")

    def find_similar(self, title: str, day: dt.date) -> dict | None:
        t = stems(title)
        for it in self.items():
            if _dt(it["start"]).date() == day and t and len(t & stems(it["title"])) / len(t | stems(it["title"])) >= 0.5:
                return it
        return None

    # ---- occurrences -----------------------------------------------------------
    @staticmethod
    def occurrences(item: dict, start: dt.datetime, end: dt.datetime) -> Iterator[tuple[dt.datetime, dt.datetime]]:
        s0, e0 = _dt(item["start"]), _dt(item["end"])
        dur = (e0 - s0) if e0 else (dt.timedelta(days=1) if item["all_day"] else dt.timedelta(0))
        until = _dt(item["until"])
        rec = item["recurrence"]
        cur, n = s0, 0
        if rec in ("daily", "weekdays", "weekly", "biweekly") and cur < start - dt.timedelta(days=15):
            step = {"daily": 1, "weekdays": 1, "weekly": 7, "biweekly": 14}[rec]
            skip = ((start - cur).days // step - 1) * step
            cur += dt.timedelta(days=max(skip, 0))
        while cur <= end and n < 2000:
            n += 1
            if until and cur > until:
                break
            ok = not (rec == "weekdays" and cur.weekday() >= 5)
            if ok and cur + dur >= start:
                yield cur, cur + dur
            if rec == "none":
                break
            cur = {"daily": lambda c: c + dt.timedelta(days=1), "weekdays": lambda c: c + dt.timedelta(days=1),
                   "weekly": lambda c: c + dt.timedelta(days=7), "biweekly": lambda c: c + dt.timedelta(days=14),
                   "monthly": lambda c: _add_months(s0, n)}[rec](cur)

    def agenda(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        out = []
        for it in self.items():
            for s, e in self.occurrences(it, start, end):
                out.append({**it, "occ_start": s, "occ_end": e})
        out.sort(key=lambda x: (x["occ_start"], not x["all_day"]))
        return out

    def conflicts(self, start: dt.datetime, end: dt.datetime, exclude: int | None = None) -> list[dict]:
        if end <= start:
            return []
        return [o for o in self.agenda(start - dt.timedelta(days=1), end)
                if o["id"] != exclude and o["kind"] not in POINT_IN_TIME | FLEXIBLE and not o["all_day"]
                and o["occ_start"] < end and o["occ_end"] > start]

    # ---- alerts ----------------------------------------------------------------
    def due_alerts(self, now: dt.datetime) -> list[dict]:
        """Warnings that are due now. If several offsets for one occurrence are due (e.g. Jarvis was closed),
        only the most urgent fires and the rest are marked as done, so the user isn't spammed."""
        horizon = now + dt.timedelta(minutes=max([max(json.loads(i["remind"]) or [0]) for i in self.items()] or [0]))
        fired = {(r["item_id"], r["occurrence"], r["offset_min"]) for r in self._q("SELECT item_id, occurrence, offset_min FROM schedule_alerts")}
        out = []
        for occ in self.agenda(now - dt.timedelta(hours=6), horizon):
            offsets = json.loads(occ["remind"] or "[]")
            key = _iso(occ["occ_start"])
            due = [o for o in offsets if occ["occ_start"] - dt.timedelta(minutes=o) <= now
                   and (now < occ["occ_start"] or (o == 0 and now < occ["occ_start"] + dt.timedelta(hours=6)))
                   and (occ["id"], key, o) not in fired]
            if not due:
                continue
            for o in due:
                self._x("INSERT OR IGNORE INTO schedule_alerts VALUES (?,?,?,?)", (occ["id"], key, o, _now()))
            out.append({**occ, "offset": min(due)})
        return out

    # ---- follow-ups --------------------------------------------------------------
    def add_followup(self, question: str, due: dt.datetime, context: str = "") -> int:
        q = stems(question)
        for f in self.followups("pending"):  # don't queue the same question twice
            if q and len(q & stems(f["question"])) / len(q | stems(f["question"])) >= 0.6:
                return f["id"]
        return self._x("INSERT INTO followups(question, context, due, created) VALUES (?,?,?,?)",
                       (question, context, _iso(due), _now())).lastrowid

    def followups(self, status: str = "pending") -> list[dict]:
        return self._q("SELECT * FROM followups WHERE status=? ORDER BY due", (status,))

    def due_followups(self, now: dt.datetime) -> list[dict]:
        return [f for f in self.followups("pending") if _dt(f["due"]) <= now]

    def set_followup(self, fid: int, status: str) -> bool:
        return self._x("UPDATE followups SET status=? WHERE id=?", (status, fid)).rowcount > 0


def schedule(memory: MemoryStore) -> ScheduleStore:
    s = getattr(memory, "_schedule", None)
    if s is None:
        s = memory._schedule = ScheduleStore(memory)
    return s
