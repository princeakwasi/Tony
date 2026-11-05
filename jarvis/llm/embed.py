"""Embedding with graceful degradation: if the embedding model is unavailable, callers get None
and fall back to keyword matching instead of crashing."""
from __future__ import annotations

import logging
import math
import re
from typing import Protocol

log = logging.getLogger(__name__)


class EmbedBackend(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class Embedder:
    def __init__(self, backend: EmbedBackend | None):
        self.backend = backend
        self._cache: dict[str, list[float]] = {}
        self._disabled = backend is None

    @property
    def available(self) -> bool:
        return not self._disabled

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if self._disabled:
            return None
        missing = [t for t in texts if t not in self._cache]
        if missing:
            try:
                for t, v in zip(missing, self.backend.embed(missing)):
                    self._cache[t] = v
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
