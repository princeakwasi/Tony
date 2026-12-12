"""SQLite-backed memory: sessions, message log (FTS5-searchable), long-term facts with embeddings, notes.

Vector search is brute-force cosine in Python. That's fine up to tens of thousands of facts on a
laptop; swap for sqlite-vec if it ever isn't."""
from __future__ import annotations

import datetime as dt
import sqlite3
import threading
import uuid
from array import array
from pathlib import Path
from typing import Any

from jarvis.llm.embed import Embedder, cosine, keyword_score, keywords

DUPLICATE_THRESHOLD = 0.88   # cosine above which a new fact silently updates an existing one
RELATED_THRESHOLD = 0.55     # cosine above which two facts are "about the same thing" (contradiction candidates)
RELEVANCE_THRESHOLD = 0.30   # minimum cosine for a fact to be injected into the prompt

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, started TEXT NOT NULL, summary TEXT DEFAULT '', ended TEXT);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, embedding BLOB, source TEXT, created TEXT NOT NULL, updated TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1, superseded_by INTEGER);
CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL, tags TEXT DEFAULT '', created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reminders (
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, due TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated TEXT NOT NULL);
"""
FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, content='messages', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END;
"""


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _pack(v: list[float] | None) -> bytes | None:
    return array("f", v).tobytes() if v else None


def _unpack(b: bytes | None) -> list[float] | None:
    if not b:
        return None
    a = array("f")
    a.frombytes(b)
    return a.tolist()


class MemoryStore:
    def __init__(self, db_path: str | Path, embedder: Embedder | None = None):
        if str(db_path) != ":memory:":
            Path(db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            db_path = str(Path(db_path).expanduser())
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.embedder = embedder or Embedder(None)
        with self.lock:
            self.db.executescript(SCHEMA)
            for table, col, decl in (("facts", "active", "INTEGER NOT NULL DEFAULT 1"),
                                     ("facts", "superseded_by", "INTEGER"), ("sessions", "ended", "TEXT")):
                cols = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
                if col not in cols:  # databases created before these columns existed
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            try:
                self.db.executescript(FTS_SCHEMA)
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False
            self.db.commit()

    # ---- sessions / messages -------------------------------------------------
    def new_session(self) -> str:
        sid = uuid.uuid4().hex[:12]
        with self.lock:
            self.db.execute("INSERT INTO sessions(id, started) VALUES (?, ?)", (sid, _now()))
            self.db.commit()
        return sid

    def add_message(self, session_id: str, role: str, content: str) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO messages(session_id, role, content, ts) VALUES (?,?,?,?)", (session_id, role, content, _now())
            )
            self.db.commit()

    def set_summary(self, session_id: str, summary: str) -> None:
        with self.lock:
            self.db.execute("UPDATE sessions SET summary=? WHERE id=?", (summary, session_id))
            self.db.commit()

    def end_session(self, session_id: str) -> None:
        with self.lock:
            self.db.execute("UPDATE sessions SET ended=? WHERE id=? AND ended IS NULL", (_now(), session_id))
            self.db.commit()

    def session_transcript(self, session_id: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT role, content, ts FROM messages WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def recent_messages(self, limit: int = 12, max_age_hours: float = 12, exclude_session: str = "") -> list[dict[str, Any]]:
        """The last few things said (any session), oldest first, if they're recent: lets a restarted Tony pick up
        the conversation where it was."""
        cutoff = (dt.datetime.now().astimezone() - dt.timedelta(hours=max_age_hours)).isoformat(timespec="seconds")
        with self.lock:
            rows = self.db.execute(
                "SELECT role, content, ts, session_id FROM messages WHERE role IN ('user','assistant') AND session_id != ? "
                "ORDER BY id DESC LIMIT ?", (exclude_session, limit)).fetchall()
        out = []
        for r in reversed(rows):
            try:
                if dt.datetime.fromisoformat(r["ts"]).astimezone() < dt.datetime.fromisoformat(cutoff):
                    continue
            except ValueError:
                continue
            out.append(dict(r))
        return out

    def recent_summaries(self, limit: int = 10, exclude: str = "") -> list[dict[str, Any]]:
        """Past sessions' summaries, newest first, so 'what did we discuss last week' works across sessions."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id, started, summary FROM sessions WHERE summary != '' AND id != ? ORDER BY started DESC LIMIT ?",
                (exclude, limit)).fetchall()
        return [dict(r) for r in rows]

    def search_summaries(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        terms = keywords(query)
        hits = []
        for s in self.recent_summaries(limit=200):
            score = keyword_score(query, s["summary"])
            if score > 0 or (terms and terms & keywords(s["summary"])):
                hits.append((score, s))
        hits.sort(key=lambda x: x[0], reverse=True)
        return [s for _, s in hits[:limit]]

    def last_user_message_time(self) -> dt.datetime | None:
        """When the user last said anything to Tony (any session), or None if never."""
        with self.lock:
            r = self.db.execute("SELECT max(ts) AS ts FROM messages WHERE role='user'").fetchone()
        try:
            return dt.datetime.fromisoformat(r["ts"]) if r and r["ts"] else None
        except ValueError:
            return None

    # ---- key/value (small durable settings: last review date, etc.) -----------
    def kv_get(self, key: str, default: str = "") -> str:
        with self.lock:
            r = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def kv_set(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT INTO kv(key, value, updated) VALUES (?,?,?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated", (key, value, _now()))
            self.db.commit()

    def messages_containing(self, words: list[str], limit: int = 400) -> list[dict[str, Any]]:
        """User/assistant messages containing any of these words (case-insensitive), newest first."""
        if not words:
            return []
        where = " OR ".join("content LIKE ?" for _ in words)
        with self.lock:
            rows = self.db.execute(
                f"SELECT id, role, content, ts FROM messages WHERE role IN ('user','assistant') AND ({where}) "
                "ORDER BY id DESC LIMIT ?", (*[f"%{w}%" for w in words], limit)).fetchall()
        return [dict(r) for r in rows]

    def search_messages(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        terms = sorted(keywords(query))
        if not terms:
            return []
        with self.lock:
            if self.fts:
                match = " OR ".join(f'"{t}"' for t in terms)
                rows = self.db.execute(
                    "SELECT m.role, m.content, m.ts FROM messages_fts f JOIN messages m ON m.id=f.rowid "
                    "WHERE messages_fts MATCH ? ORDER BY bm25(messages_fts) LIMIT ?",
                    (match, limit),
                ).fetchall()
            else:
                where = " OR ".join("content LIKE ?" for _ in terms)
                rows = self.db.execute(
                    f"SELECT role, content, ts FROM messages WHERE {where} ORDER BY id DESC LIMIT ?",
                    (*[f"%{t}%" for t in terms], limit),
                ).fetchall()
        return [dict(r) for r in rows]

    # ---- facts ---------------------------------------------------------------
    def _all_facts(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT id, text, embedding, source, updated FROM facts WHERE active=1").fetchall()
        return [{**dict(r), "embedding": _unpack(r["embedding"])} for r in rows]

    def related_facts(self, text: str, threshold: float = RELATED_THRESHOLD, k: int = 8) -> list[dict[str, Any]]:
        """Active facts about the same thing as `text` -- candidates a new fact might update or contradict.
        Uses embeddings when available, else keyword overlap."""
        vec = self.embedder.embed_one(text)
        scored = []
        for f in self._all_facts():
            if f["text"].lower() == text.strip().lower():
                continue
            if vec and f["embedding"] and len(f["embedding"]) == len(vec):
                s = cosine(vec, f["embedding"])
            else:
                s = keyword_score(text, f["text"])
            if s >= threshold:
                scored.append((s, f))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"id": f["id"], "text": f["text"], "score": round(s, 3), "updated": f.get("updated", "")}
                for s, f in scored[:k]]

    def supersede_facts(self, old_ids: list[int], new_text: str, source: str = "auto") -> int:
        """Replace one or more facts with a corrected one: the old facts are kept but marked inactive (history),
        linked to the new fact. Returns the new fact's id."""
        new_id, _ = self.upsert_fact(new_text, source)
        with self.lock:
            for oid in old_ids:
                if oid != new_id:
                    self.db.execute("UPDATE facts SET active=0, superseded_by=?, updated=? WHERE id=?", (new_id, _now(), oid))
            self.db.commit()
        return new_id

    def history_of(self, fact_id: int) -> list[dict[str, Any]]:
        """Facts that were superseded by this one (what Jarvis used to believe)."""
        with self.lock:
            rows = self.db.execute("SELECT id, text, updated FROM facts WHERE superseded_by=? ORDER BY updated", (fact_id,)).fetchall()
        return [dict(r) for r in rows]

    def upsert_fact(self, text: str, source: str = "auto") -> tuple[int, bool]:
        """Insert a fact, or replace a near-duplicate. Returns (id, created)."""
        text = text.strip()
        vec = self.embedder.embed_one(text)
        best_id, best = None, 0.0
        for f in self._all_facts():
            if f["text"].lower() == text.lower():
                best_id, best = f["id"], 1.0
                break
            if vec and f["embedding"] and len(f["embedding"]) == len(vec):
                s = cosine(vec, f["embedding"])
                if s > best:
                    best_id, best = f["id"], s
        with self.lock:
            if best_id is not None and best >= DUPLICATE_THRESHOLD:
                self.db.execute(
                    "UPDATE facts SET text=?, embedding=?, source=?, updated=? WHERE id=?",
                    (text, _pack(vec), source, _now(), best_id),
                )
                self.db.commit()
                return best_id, False
            cur = self.db.execute(
                "INSERT INTO facts(text, embedding, source, created, updated) VALUES (?,?,?,?,?)",
                (text, _pack(vec), source, _now(), _now()),
            )
            self.db.commit()
            return cur.lastrowid, True

    def embed_missing_facts(self, batch: int = 16, pause: float = 0.0) -> int:
        """Facts saved while meaning-matching was off have no vector (they'd only ever match by keywords):
        give them one now, `batch` at a time with `pause` seconds between (the user's own messages use the same
        local model meanwhile). -> how many were done."""
        import time
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT id, text FROM facts WHERE active=1 AND embedding IS NULL ORDER BY id").fetchall()]
        done = 0
        for i in range(0, len(rows), batch):
            if i and pause:
                time.sleep(pause)
            part = rows[i:i + batch]
            vecs = self.embedder.embed([r["text"] for r in part])
            if not vecs:
                break
            with self.lock:
                self.db.executemany("UPDATE facts SET embedding=? WHERE id=?",
                                    [(_pack(v), r["id"]) for v, r in zip(vecs, part)])
                self.db.commit()
            done += len(part)
        return done

    def relevant_facts(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        facts = self._all_facts()
        if not facts:
            return []
        qv = self.embedder.embed_one(query)
        scored = []
        for f in facts:
            if qv and f["embedding"] and len(f["embedding"]) == len(qv):
                s = cosine(qv, f["embedding"])
                if s >= RELEVANCE_THRESHOLD:
                    scored.append((s, f))
            else:
                s = keyword_score(query, f["text"])
                if s > 0:
                    scored.append((s, f))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"id": f["id"], "text": f["text"], "score": round(s, 3), "updated": f.get("updated", "")}
                for s, f in scored[:k]]

    def list_facts(self, include_inactive: bool = False) -> list[dict[str, Any]]:
        where = "" if include_inactive else " WHERE active=1"
        with self.lock:
            return [dict(r) for r in self.db.execute(f"SELECT id, text, source, updated, active FROM facts{where} ORDER BY id").fetchall()]

    def delete_fact(self, fact_id: int) -> bool:
        with self.lock:
            cur = self.db.execute("DELETE FROM facts WHERE id=?", (fact_id,))
            self.db.commit()
            return cur.rowcount > 0

    # ---- notes ---------------------------------------------------------------
    def add_note(self, text: str, tags: str = "") -> int:
        with self.lock:
            cur = self.db.execute("INSERT INTO notes(text, tags, created) VALUES (?,?,?)", (text, tags, _now()))
            self.db.commit()
            return cur.lastrowid

    def search_notes(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        with self.lock:
            if not query.strip():
                rows = self.db.execute("SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            else:
                terms = sorted(keywords(query)) or [query.strip()]
                where = " OR ".join("(text LIKE ? OR tags LIKE ?)" for _ in terms)
                params = [p for t in terms for p in (f"%{t}%", f"%{t}%")]
                rows = self.db.execute(f"SELECT * FROM notes WHERE {where} ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
        return [dict(r) for r in rows]

    def delete_note(self, note_id: int) -> bool:
        with self.lock:
            cur = self.db.execute("DELETE FROM notes WHERE id=?", (note_id,))
            self.db.commit()
            return cur.rowcount > 0

    # ---- reminders -----------------------------------------------------------
    # `due` is stored as an aware ISO timestamp converted to UTC so string comparison orders correctly.
    def add_reminder(self, text: str, due: dt.datetime) -> int:
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO reminders(text, due, created) VALUES (?,?,?)",
                (text, due.astimezone(dt.timezone.utc).isoformat(timespec="seconds"), _now()),
            )
            self.db.commit()
            return cur.lastrowid

    def _reminder_rows(self, where: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(f"SELECT id, text, due FROM reminders WHERE {where} ORDER BY due", params).fetchall()
        return [{**dict(r), "due": dt.datetime.fromisoformat(r["due"]).astimezone()} for r in rows]

    def pending_reminders(self) -> list[dict[str, Any]]:
        return self._reminder_rows("done=0")

    def due_reminders(self, now: dt.datetime | None = None) -> list[dict[str, Any]]:
        now = (now or dt.datetime.now().astimezone()).astimezone(dt.timezone.utc).isoformat(timespec="seconds")
        return self._reminder_rows("done=0 AND due<=?", (now,))

    def complete_reminder(self, rid: int) -> bool:
        with self.lock:
            cur = self.db.execute("UPDATE reminders SET done=1 WHERE id=? AND done=0", (rid,))
            self.db.commit()
            return cur.rowcount > 0

    def stats(self) -> dict[str, int]:
        with self.lock:
            return {
                t: self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("sessions", "messages", "facts", "notes", "reminders")
            }

    def close(self) -> None:
        with self.lock:
            self.db.close()
