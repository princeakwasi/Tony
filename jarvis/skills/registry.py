"""Discovers skills and picks the few relevant to each request.

Small local models degrade badly when shown many tools, so we only offer the top-k skills by
embedding similarity (keyword overlap if embeddings are down)."""
from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from typing import Any

from jsonschema import Draft202012Validator

from jarvis.llm.embed import Embedder, cosine, keyword_score

from .base import Skill, SkillContext

log = logging.getLogger(__name__)


class SkillRegistry:
    def __init__(self, skills: list[Skill], embedder: Embedder | None = None):
        self.skills: dict[str, Skill] = {s.name: s for s in skills}
        self.embedder = embedder or Embedder(None)
        self._validators = {s.name: Draft202012Validator(s.parameters) for s in skills}

    @classmethod
    def discover(cls, ctx: SkillContext, embedder: Embedder | None = None, package: str = "jarvis.skills") -> "SkillRegistry":
        pkg = importlib.import_module(package)
        found: list[Skill] = []
        for mod_info in pkgutil.iter_modules(pkg.__path__):
            if mod_info.name in {"base", "registry"} or mod_info.name.startswith("_"):
                continue
            try:
                mod = importlib.import_module(f"{package}.{mod_info.name}")
            except Exception as e:
                log.warning("failed to load skill module %s: %s", mod_info.name, e)
                continue
            for _, obj in inspect.getmembers(mod, inspect.isclass):
                if issubclass(obj, Skill) and obj is not Skill and obj.__module__ == mod.__name__ and hasattr(obj, "name"):
                    found.append(obj(ctx))
        return cls(found, embedder)

    def get(self, name: str) -> Skill | None:
        return self.skills.get(name)

    def _doc(self, s: Skill) -> str:
        return f"{s.name.replace('_', ' ')}: {s.description} {s.keywords}".strip()

    def select(self, query: str, k: int) -> list[Skill]:
        pinned = [s for s in self.skills.values() if s.always_offer]
        rest = [s for s in self.skills.values() if not s.always_offer]
        if len(rest) <= k:
            return pinned + rest
        vecs = self.embedder.embed([query] + [self._doc(s) for s in rest])
        if vecs:
            qv = vecs[0]
            scored = [(cosine(qv, v), s) for v, s in zip(vecs[1:], rest)]
        else:
            scored = [(keyword_score(query, self._doc(s)), s) for s in rest]
        scored.sort(key=lambda x: x[0], reverse=True)
        return pinned + [s for _, s in scored[:k]]

    def validate(self, name: str, args: dict[str, Any]) -> list[str]:
        v = self._validators.get(name)
        if v is None:
            return [f"unknown tool '{name}'"]
        return [f"{'/'.join(map(str, e.path)) or 'arguments'}: {e.message}" for e in v.iter_errors(args)]
