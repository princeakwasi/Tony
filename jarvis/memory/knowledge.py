"""Personal knowledge base (RAG): index the user's documents into chunks + embeddings, search semantically.

Re-indexing skips files whose mtime/size are unchanged. Falls back to keyword scoring if embeddings
are unavailable. Brute-force cosine; fine for a few thousand documents on a laptop."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from jarvis.llm.embed import cosine, keyword_score

from .store import MemoryStore, _now, _pack, _unpack

SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_sources (path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL, chunks INTEGER NOT NULL, indexed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kb_chunks (id INTEGER PRIMARY KEY, path TEXT NOT NULL, idx INTEGER NOT NULL, text TEXT NOT NULL, embedding BLOB);
CREATE INDEX IF NOT EXISTS kb_chunks_path ON kb_chunks(path);
"""
SUPPORTED = {".txt", ".md", ".markdown", ".pdf", ".docx", ".csv", ".rst", ".html", ".htm", ".json", ".py", ".org"}
CHUNK, OVERLAP = 1200, 200


def chunk_text(text: str, size: int = CHUNK, overlap: int = OVERLAP) -> list[str]:
    """Split on paragraph boundaries where possible, hard-split very long paragraphs."""
    paras = [p.strip() for p in text.replace("\r", "").split("\n\n") if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(p[:size])
            p = p[size - overlap:]
        if len(cur) + len(p) + 2 > size and cur:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n\n" + p if overlap else p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


class KnowledgeBase:
    def __init__(self, memory: MemoryStore, extract: Callable[[Path], str]):
        self.m = memory
        self.extract = extract
        with memory.lock:
            memory.db.executescript(SCHEMA)
            memory.db.commit()

    def index_path(self, root: Path, max_files: int = 2000) -> dict[str, Any]:
        files = [root] if root.is_file() else [
            Path(d) / f for d, dirs, fs in os.walk(root) for f in fs
            if not any(part.startswith(".") for part in Path(d).relative_to(root).parts)
        ]
        files = [f for f in files if f.suffix.lower() in SUPPORTED][:max_files]
        stats = {"indexed": 0, "unchanged": 0, "failed": [], "chunks": 0}
        for f in files:
            st = f.stat()
            with self.m.lock:
                row = self.m.db.execute("SELECT mtime, size FROM kb_sources WHERE path=?", (str(f),)).fetchone()
            if row and row["mtime"] == st.st_mtime and row["size"] == st.st_size:
                stats["unchanged"] += 1
                continue
            try:
                chunks = chunk_text(self.extract(f))
            except Exception as e:
                stats["failed"].append(f"{f.name}: {e}")
                continue
            vecs = []
            for i in range(0, len(chunks), 32):
                batch = self.m.embedder.embed([f"{f.name}\n{c}" for c in chunks[i:i + 32]])
                vecs += batch if batch else [None] * len(chunks[i:i + 32])
            with self.m.lock:
                self.m.db.execute("DELETE FROM kb_chunks WHERE path=?", (str(f),))
                self.m.db.executemany("INSERT INTO kb_chunks(path, idx, text, embedding) VALUES (?,?,?,?)",
                                      [(str(f), i, c, _pack(v)) for i, (c, v) in enumerate(zip(chunks, vecs))])
                self.m.db.execute("INSERT OR REPLACE INTO kb_sources VALUES (?,?,?,?,?)",
                                  (str(f), st.st_mtime, st.st_size, len(chunks), _now()))
                self.m.db.commit()
            stats["indexed"] += 1
            stats["chunks"] += len(chunks)
        return stats

    def search(self, query: str, k: int = 5, path_filter: str = "") -> list[dict[str, Any]]:
        with self.m.lock:
            rows = self.m.db.execute(
                "SELECT path, idx, text, embedding FROM kb_chunks" + (" WHERE path LIKE ?" if path_filter else ""),
                ((f"%{path_filter}%",) if path_filter else ()),
            ).fetchall()
        if not rows:
            return []
        qv = self.m.embedder.embed_one(query)
        scored = []
        for r in rows:
            v = _unpack(r["embedding"])
            s = cosine(qv, v) if qv and v and len(v) == len(qv) else keyword_score(query, r["text"])
            scored.append((s, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"path": r["path"], "chunk": r["idx"], "text": r["text"], "score": round(s, 3)} for s, r in scored[:k] if s > 0]

    def sources(self) -> list[dict[str, Any]]:
        with self.m.lock:
            return [dict(r) for r in self.m.db.execute("SELECT path, chunks, indexed FROM kb_sources ORDER BY path").fetchall()]

    def remove(self, path_prefix: str) -> int:
        with self.m.lock:
            n = self.m.db.execute("DELETE FROM kb_sources WHERE path LIKE ?", (f"{path_prefix}%",)).rowcount
            self.m.db.execute("DELETE FROM kb_chunks WHERE path LIKE ?", (f"{path_prefix}%",))
            self.m.db.commit()
            return n
