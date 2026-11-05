"""Skill contract. A skill is a class with a name, a description the model reads, a JSON-schema
for its arguments, and a run() that returns text for the model to observe."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar


@dataclass
class SkillContext:
    """Shared services handed to every skill at construction time."""
    config: dict[str, Any] = field(default_factory=dict)
    memory: Any = None  # jarvis.memory.MemoryStore
    router: Any = None  # jarvis.llm.Router, for skills that need a model (e.g. vision)
    ask: Any = None     # callable(question, options) -> answer; None when no human is available
    registry: Any = None  # jarvis.skills.SkillRegistry, for skills that register new skills (self-extension)


class Skill:
    name: ClassVar[str]
    description: ClassVar[str]
    parameters: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}
    risky: ClassVar[bool] = False       # requires user confirmation before running
    always_offer: ClassVar[bool] = False  # bypass relevance selection (keep this rare)
    keywords: ClassVar[str] = ""          # extra retrieval terms/synonyms; not shown to the model

    def __init__(self, ctx: SkillContext):
        self.ctx = ctx

    def run(self, **kwargs: Any) -> str:
        raise NotImplementedError

    def is_risky(self, args: dict[str, Any]) -> bool:
        """Override for argument-dependent risk (e.g. file writes but not reads)."""
        return self.risky

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"{self.name}({', '.join(f'{k}={v!r}' for k, v in args.items())})"

    @classmethod
    def schema(cls) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": cls.name, "description": cls.description, "parameters": cls.parameters},
        }


class SkillError(Exception):
    """Raise for expected failures; the message is shown to the model so it can adapt."""
