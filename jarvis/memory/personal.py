"""Structured personal data: tasks, contacts, expenses, taught procedures. Shares the MemoryStore DB."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .store import MemoryStore, _now

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, notes TEXT DEFAULT '', due TEXT, priority TEXT DEFAULT 'normal',
  project TEXT DEFAULT '', done INTEGER DEFAULT 0, created TEXT NOT NULL, completed TEXT);
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, email TEXT DEFAULT '', phone TEXT DEFAULT '',
  birthday TEXT DEFAULT '', notes TEXT DEFAULT '', updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY, amount REAL NOT NULL, currency TEXT NOT NULL, category TEXT NOT NULL,
  note TEXT DEFAULT '', day TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS income (
  id INTEGER PRIMARY KEY, amount REAL NOT NULL, currency TEXT NOT NULL, source TEXT NOT NULL,
  stream TEXT NOT NULL, day TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blog_posts (
  id INTEGER PRIMARY KEY, topic TEXT NOT NULL, title TEXT NOT NULL, html TEXT NOT NULL, labels TEXT DEFAULT '[]',
  summary TEXT DEFAULT '', social TEXT DEFAULT '', sources TEXT DEFAULT '[]', warnings TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft', url TEXT DEFAULT '', shares TEXT DEFAULT '', created TEXT NOT NULL, published TEXT,
  originality REAL, remote_id TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS procedures (
  name TEXT PRIMARY KEY COLLATE NOCASE, description TEXT DEFAULT '', steps TEXT NOT NULL, updated TEXT NOT NULL);
"""
PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}


class PersonalData:
    def __init__(self, memory: MemoryStore):
        self.m = memory
        with memory.lock:
            memory.db.executescript(SCHEMA)
            cols = {r[1] for r in memory.db.execute("PRAGMA table_info(blog_posts)")}
            if "originality" not in cols:  # databases created before the copy-check score existed
                memory.db.execute("ALTER TABLE blog_posts ADD COLUMN originality REAL")
            if "remote_id" not in cols:  # id of the matching draft saved in Blogger
                memory.db.execute("ALTER TABLE blog_posts ADD COLUMN remote_id TEXT DEFAULT ''")
            memory.db.commit()

    def _q(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self.m.lock:
            return [dict(r) for r in self.m.db.execute(sql, params).fetchall()]

    def _x(self, sql: str, params: tuple = ()):
        with self.m.lock:
            cur = self.m.db.execute(sql, params)
            self.m.db.commit()
            return cur

    # ---- tasks ---------------------------------------------------------------
    def add_task(self, title: str, due: str | None = None, priority: str = "normal", project: str = "", notes: str = "") -> int:
        return self._x("INSERT INTO tasks(title, due, priority, project, notes, created) VALUES (?,?,?,?,?,?)",
                       (title, due, priority, project, notes, _now())).lastrowid

    def get_task(self, tid: int) -> dict | None:
        r = self._q("SELECT * FROM tasks WHERE id=?", (tid,))
        return r[0] if r else None

    def update_task(self, tid: int, **fields: Any) -> bool:
        fields = {k: v for k, v in fields.items() if v is not None and k in {"title", "due", "priority", "project", "notes"}}
        if not fields:
            return self.get_task(tid) is not None
        sets = ", ".join(f"{k}=?" for k in fields)
        return self._x(f"UPDATE tasks SET {sets} WHERE id=?", (*fields.values(), tid)).rowcount > 0

    def complete_task(self, tid: int) -> bool:
        return self._x("UPDATE tasks SET done=1, completed=? WHERE id=? AND done=0", (_now(), tid)).rowcount > 0

    def delete_task(self, tid: int) -> bool:
        return self._x("DELETE FROM tasks WHERE id=?", (tid,)).rowcount > 0

    def list_tasks(self, status: str = "open", project: str = "", due_within_days: int | None = None) -> list[dict]:
        where, params = [], []
        if status != "all":
            where.append("done=?")
            params.append(1 if status == "done" else 0)
        if project:
            where.append("project LIKE ?")
            params.append(f"%{project}%")
        if due_within_days is not None:
            where.append("due IS NOT NULL AND due<=?")
            params.append((dt.date.today() + dt.timedelta(days=due_within_days)).isoformat())
        rows = self._q("SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else ""), tuple(params))
        rows.sort(key=lambda t: (t["done"], t["due"] is None, t["due"] or "", PRIORITY_ORDER.get(t["priority"], 1), t["id"]))
        return rows

    # ---- contacts --------------------------------------------------------------
    def save_contact(self, name: str, **fields: Any) -> tuple[int, bool]:
        fields = {k: v for k, v in fields.items() if v is not None and k in {"email", "phone", "birthday", "notes"}}
        existing = self._q("SELECT id FROM contacts WHERE name=?", (name,))
        if existing:
            cid = existing[0]["id"]
            if fields:
                sets = ", ".join(f"{k}=?" for k in fields)
                self._x(f"UPDATE contacts SET {sets}, updated=? WHERE id=?", (*fields.values(), _now(), cid))
            return cid, False
        cols = ["name", *fields, "updated"]
        cid = self._x(f"INSERT INTO contacts({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      (name, *fields.values(), _now())).lastrowid
        return cid, True

    def find_contacts(self, query: str) -> list[dict]:
        q = f"%{query.strip()}%"
        return self._q("SELECT * FROM contacts WHERE name LIKE ? OR email LIKE ? OR phone LIKE ? OR notes LIKE ? ORDER BY name",
                       (q, q, q, q))

    def all_contacts(self) -> list[dict]:
        return self._q("SELECT * FROM contacts ORDER BY name")

    # ---- expenses --------------------------------------------------------------
    def log_expense(self, amount: float, currency: str, category: str, note: str = "", day: str | None = None) -> int:
        return self._x("INSERT INTO expenses(amount, currency, category, note, day, created) VALUES (?,?,?,?,?,?)",
                       (amount, currency.upper(), category.lower(), note, day or dt.date.today().isoformat(), _now())).lastrowid

    def expenses_between(self, start: str, end: str) -> list[dict]:
        return self._q("SELECT * FROM expenses WHERE day>=? AND day<=? ORDER BY day", (start, end))

    def log_income(self, amount: float, currency: str, source: str, stream: str, day: str | None = None) -> int:
        return self._x("INSERT INTO income(amount, currency, source, stream, day, created) VALUES (?,?,?,?,?,?)",
                       (amount, currency.upper(), source, stream.lower(), day or dt.date.today().isoformat(), _now())).lastrowid

    def income_between(self, start: str, end: str) -> list[dict]:
        return self._q("SELECT * FROM income WHERE day>=? AND day<=? ORDER BY day", (start, end))

    def delete_expense(self, eid: int) -> bool:
        return self._x("DELETE FROM expenses WHERE id=?", (eid,)).rowcount > 0

    # ---- blog ----------------------------------------------------------------
    def add_blog_draft(self, **f: Any) -> int:
        cols = [*f, "created"]
        return self._x(f"INSERT INTO blog_posts({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", (*f.values(), _now())).lastrowid

    def get_blog_post(self, pid: int) -> dict | None:
        r = self._q("SELECT * FROM blog_posts WHERE id=?", (pid,))
        return r[0] if r else None

    def update_blog_post(self, pid: int, **f: Any) -> None:
        self._x(f"UPDATE blog_posts SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), pid))

    def blog_posts(self, status: str = "", limit: int = 20) -> list[dict]:
        if status:
            return self._q("SELECT * FROM blog_posts WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
        return self._q("SELECT * FROM blog_posts ORDER BY id DESC LIMIT ?", (limit,))

    # ---- procedures ------------------------------------------------------------
    def save_procedure(self, name: str, steps: str, description: str = "") -> bool:
        created = not self._q("SELECT 1 FROM procedures WHERE name=?", (name,))
        self._x("INSERT INTO procedures(name, description, steps, updated) VALUES (?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET description=excluded.description, steps=excluded.steps, updated=excluded.updated",
                (name, description, steps, _now()))
        return created

    def get_procedure(self, name: str) -> dict | None:
        r = self._q("SELECT * FROM procedures WHERE name=?", (name,))
        if not r:
            r = self._q("SELECT * FROM procedures WHERE name LIKE ? ORDER BY length(name) LIMIT 1", (f"%{name}%",))
        return r[0] if r else None

    def list_procedures(self) -> list[dict]:
        return self._q("SELECT name, description FROM procedures ORDER BY name")

    def delete_procedure(self, name: str) -> bool:
        return self._x("DELETE FROM procedures WHERE name=?", (name,)).rowcount > 0


def personal(memory: MemoryStore) -> PersonalData:
    """One PersonalData per MemoryStore (tables created once)."""
    pd = getattr(memory, "_personal", None)
    if pd is None:
        pd = memory._personal = PersonalData(memory)
    return pd
