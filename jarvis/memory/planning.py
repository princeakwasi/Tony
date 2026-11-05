"""Daily plans: what the user intended to do, the time blocks Jarvis placed, and the evening review."""
from __future__ import annotations

import datetime as dt
import json
from typing import Any

from .store import MemoryStore, _now

SCHEMA = """
CREATE TABLE IF NOT EXISTS day_plans (
  day TEXT PRIMARY KEY, raw TEXT DEFAULT '', items TEXT DEFAULT '[]', asked_morning INTEGER DEFAULT 0,
  asked_evening INTEGER DEFAULT 0, reviewed INTEGER DEFAULT 0, review TEXT DEFAULT '', updated TEXT NOT NULL);
"""


class PlanStore:
    def __init__(self, memory: MemoryStore):
        self.m = memory
        with memory.lock:
            memory.db.executescript(SCHEMA)
            memory.db.commit()

    def get(self, day: dt.date) -> dict | None:
        with self.m.lock:
            r = self.m.db.execute("SELECT * FROM day_plans WHERE day=?", (day.isoformat(),)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["items"] = json.loads(d["items"] or "[]")
        return d

    def _ensure(self, day: dt.date) -> None:
        with self.m.lock:
            self.m.db.execute("INSERT OR IGNORE INTO day_plans(day, updated) VALUES (?, ?)", (day.isoformat(), _now()))
            self.m.db.commit()

    def save_plan(self, day: dt.date, raw: str, items: list[dict[str, Any]]) -> None:
        self._ensure(day)
        with self.m.lock:
            self.m.db.execute("UPDATE day_plans SET raw=?, items=?, reviewed=0, review='', updated=? WHERE day=?",
                              (raw, json.dumps(items), _now(), day.isoformat()))
            self.m.db.commit()

    def set_items(self, day: dt.date, items: list[dict[str, Any]]) -> None:
        with self.m.lock:
            self.m.db.execute("UPDATE day_plans SET items=?, updated=? WHERE day=?", (json.dumps(items), _now(), day.isoformat()))
            self.m.db.commit()

    def mark(self, day: dt.date, **flags: Any) -> None:
        self._ensure(day)
        with self.m.lock:
            self.m.db.execute(f"UPDATE day_plans SET {', '.join(f'{k}=?' for k in flags)}, updated=? WHERE day=?",
                              (*flags.values(), _now(), day.isoformat()))
            self.m.db.commit()

    def has_plan(self, day: dt.date) -> bool:
        p = self.get(day)
        return bool(p and p["items"])

    def streak(self, today: dt.date) -> int:
        """Consecutive days (ending today or yesterday) with a reviewed plan where at least one item got done."""
        n, day = 0, today
        p = self.get(day)
        if not (p and p["reviewed"]):
            day -= dt.timedelta(days=1)
        while (p := self.get(day)) and p["reviewed"] and any(i.get("status") == "done" for i in p["items"]):
            n += 1
            day -= dt.timedelta(days=1)
        return n


def plans(memory: MemoryStore) -> PlanStore:
    s = getattr(memory, "_plans", None)
    if s is None:
        s = memory._plans = PlanStore(memory)
    return s
