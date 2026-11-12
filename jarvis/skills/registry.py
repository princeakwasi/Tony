"""Discovers skills and picks the few relevant to each request.

Small local models degrade badly when shown many tools, so we only offer the top-k skills by
embedding similarity (keyword overlap if embeddings are down)."""
from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
import re
from typing import Any

from jsonschema import Draft202012Validator

import math

from jarvis.llm.embed import Embedder, cosine, stems

from .base import Skill, SkillContext

log = logging.getLogger(__name__)


class SkillRegistry:
    def __init__(self, skills: list[Skill], embedder: Embedder | None = None):
        self.skills: dict[str, Skill] = {s.name: s for s in skills}
        self.embedder = embedder or Embedder(None)
        self._localize(skills)
        self._reindex()

    def _localize(self, skills: list[Skill]) -> None:
        """Rewrite the 'Jarvis' token in each skill's description/keywords to the configured assistant name."""
        from jarvis.config import assistant_name
        from .base import localize_skill

        cfg = next((s.ctx.config for s in skills if getattr(s, "ctx", None) and s.ctx.config), {})
        name = assistant_name(cfg)
        for s in skills:
            localize_skill(s, name)

    def _reindex(self) -> None:
        skills = list(self.skills.values())
        self._validators = {s.name: Draft202012Validator(s.parameters) for s in skills}
        # lexical index: IDF-weighted stem overlap, with extra weight for words in the skill's name
        self._terms = {s.name: stems(self._doc(s)) for s in skills}
        self._name_terms = {s.name: stems(s.name.replace("_", " ")) for s in skills}
        n = len(skills) or 1
        df: dict[str, int] = {}
        for terms in self._terms.values():
            for t in terms:
                df[t] = df.get(t, 0) + 1
        self._idf = {t: math.log(1 + n / c) for t, c in df.items()}

    def add(self, skills: list[Skill]) -> None:
        """Register skills into a running assistant (e.g. a freshly approved custom skill) and rebuild the index."""
        self._localize(skills)
        for s in skills:
            self.skills[s.name] = s
        self._reindex()

    def remove(self, name: str) -> bool:
        if name in self.skills:
            del self.skills[name]
            self._reindex()
            return True
        return False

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

    def warm(self) -> None:
        """Embed every skill description now (call in a background thread at startup) so the user's
        first request doesn't pay for embedding all skills on a CPU."""
        self.embedder.embed([self._doc(s) for s in self.skills.values()])

    def _doc(self, s: Skill) -> str:
        return f"{s.name.replace('_', ' ')}: {s.description} {s.keywords}".strip()

    def select(self, query: str, k: int, sticky: list[str] | tuple[str, ...] = ()) -> list[Skill]:
        """Pinned skills + skills used in the previous turn (so follow-ups like 'now email it' keep their tools)
        + top-k by relevance."""
        avoided = {s.name for s in self.skills.values() if getattr(s, "avoid", "") and re.search(s.avoid, query, re.I)}
        pinned = [s for s in self.skills.values() if s.always_offer and s.name not in avoided]
        pinned += [s for s in self.skills.values()
                   if not s.always_offer and s.triggers and re.search(s.triggers, query, re.I) and s.name not in avoided]
        pinned += [self.skills[n] for n in dict.fromkeys(sticky)
                   if n in self.skills and self.skills[n] not in pinned and n not in avoided]
        rest = [s for s in self.skills.values() if s not in pinned and not getattr(s, "trigger_only", False)
                and s.name not in avoided]
        if len(rest) <= k:
            return pinned + rest
        lex = [self.lexical_score(query, s) for s in rest]
        top = max(lex) or 1.0
        vecs = self.embedder.embed([query] + [self._doc(s) for s in rest])
        if vecs:  # hybrid: semantic similarity plus a lexical nudge for exact/rare-word matches
            qv = vecs[0]
            scored = [(cosine(qv, v) + 0.3 * (l / top), s) for v, l, s in zip(vecs[1:], lex, rest)]
        else:
            scored = list(zip(lex, rest))
        scored.sort(key=lambda x: x[0], reverse=True)
        return pinned + [s for _, s in scored[:k]]

    def lexical_score(self, query: str, s: Skill) -> float:
        q = stems(query)
        hits = q & self._terms[s.name]
        return sum(self._idf.get(t, 0) for t in hits) + sum(0.5 * self._idf.get(t, 0) for t in q & self._name_terms[s.name])

    def validate(self, name: str, args: dict[str, Any]) -> list[str]:
        v = self._validators.get(name)
        if v is None:
            return [f"unknown tool '{name}'"]
        return [f"{'/'.join(map(str, e.path)) or 'arguments'}: {e.message}" for e in v.iter_errors(args)]
