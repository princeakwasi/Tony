"""Embedding with graceful degradation: if the embedding model is unavailable, callers get None
and fall back to keyword matching instead of crashing."""
from __future__ import annotations

import logging
import math
import re
from typing import Protocol

log = logging.getLogger(__name__)

BATCH = 16        # texts per request: each one stays short even on a slow CPU, so a short timeout is safe
TIMEOUT = 30.0    # seconds per request. A one-line question takes well under a second; Ollama's 300 s chat timeout
                  # here made every message wait up to 5 minutes whenever Ollama was busy or stuck


class EmbedBackend(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class Embedder:
    def __init__(self, backend: EmbedBackend | None, cache_path: str | None = None):
        """`cache_path`: a small file that keeps embeddings between runs, so a restarted Tony doesn't re-embed
        all of his skill descriptions on the CPU (which made the first messages after every restart slow)."""
        self.backend = backend
        self._cache: dict[str, list[float]] = {}
        self._disabled = backend is None
        self._db = None
        self._model = str(getattr(backend, "model", "") or "")
        if cache_path and backend is not None:
            try:
                import sqlite3
                import threading
                from pathlib import Path
                path = Path(cache_path).expanduser()
                path.parent.mkdir(parents=True, exist_ok=True)
                self._db = sqlite3.connect(str(path), check_same_thread=False)
                self._db_lock = threading.Lock()
                self._db.execute("CREATE TABLE IF NOT EXISTS emb (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
                self._db.commit()
            except Exception as e:   # a cache is a nicety: never let it stop Tony
                log.warning("embedding cache unavailable (%s)", e)
                self._db = None

    def _key(self, text: str) -> str:
        import hashlib
        return hashlib.sha1(f"{self._model}\x00{text}".encode("utf-8", "replace")).hexdigest()

    def _load(self, texts: list[str]) -> None:
        if self._db is None or not texts:
            return
        import json
        keys = {self._key(t): t for t in texts}
        try:
            with self._db_lock:
                ks = list(keys)
                for i in range(0, len(ks), 400):
                    part = ks[i:i + 400]
                    rows = self._db.execute(f"SELECT k, v FROM emb WHERE k IN ({','.join('?' * len(part))})", part).fetchall()
                    for k, v in rows:
                        self._cache[keys[k]] = json.loads(v)
        except Exception as e:
            log.warning("embedding cache read failed (%s)", e)

    def _save(self, pairs: list[tuple[str, list[float]]]) -> None:
        if self._db is None:
            return
        import json
        try:
            with self._db_lock:
                self._db.executemany("INSERT OR REPLACE INTO emb(k, v) VALUES (?, ?)",
                                     [(self._key(t), json.dumps(v)) for t, v in pairs if len(t) > 40])   # documents, not one-off questions
                self._db.commit()
        except Exception as e:
            log.warning("embedding cache write failed (%s)", e)

    @property
    def available(self) -> bool:
        return not self._disabled

    def switch_on(self) -> bool:
        """After one failure embeddings stay off for the session; once the local model is back (installed,
        started, downloaded) try them again. -> working now?"""
        if self.backend is None:
            return False
        import time
        try:              # asked directly, still switched off meanwhile: a stuck Ollama never holds up messages
            ok = bool(self.backend.embed([f"check {time.time()}"]))   # new text each time: really asks the model
        except Exception as e:
            log.warning("embeddings still unavailable: %s", e)
            return False
        if ok:
            self._disabled = False
        return ok

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if self._disabled:
            return None
        missing = [t for t in texts if t not in self._cache]
        if missing:
            self._load(missing)
            missing = [t for t in missing if t not in self._cache]
        if missing:
            try:
                for i in range(0, len(missing), BATCH):
                    part = missing[i:i + BATCH]
                    fresh = list(zip(part, self.backend.embed(part)))
                    for t, v in fresh:
                        self._cache[t] = v
                    self._save(fresh)
            except Exception as e:
                log.warning("embeddings unavailable, falling back to keyword matching: %s", e)
                self._disabled = True
                return None
        return [self._cache[t] for t in texts]

    def embed_one(self, text: str) -> list[float] | None:
        r = self.embed([text])
        return r[0] if r else None


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "to", "of", "and", "or", "in", "on", "for", "is", "it", "me", "my", "i", "you", "what", "how", "can", "please", "with", "this", "that"}


def keywords(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


def stem(w: str) -> str:
    """Tiny suffix stripper: enough to match reminders/reminder, files/file, emails/email."""
    for suf in ("ies", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def stems(text: str) -> set[str]:
    return {stem(w) for w in keywords(text)}


def keyword_score(query: str, doc: str) -> float:
    q, d = keywords(query), keywords(doc)
    return len(q & d) / (len(q) or 1)
