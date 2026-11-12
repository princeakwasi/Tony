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
    trigger_only: ClassVar[bool] = False  # offered only when `triggers` match (a niche tool whose wording would
                                          # otherwise crowd out everyday tools in the relevance ranking)
    keywords: ClassVar[str] = ""          # extra retrieval terms/synonyms; not shown to the model
    triggers: ClassVar[str] = ""          # regex (case-insensitive): always offer this skill when the request matches
    avoid: ClassVar[str] = ""             # regex: never offer this skill when the request matches (the wrong tool
                                          # for that wording, e.g. a screenshot for "the picture I sent")
    direct: ClassVar[str] = ""            # regex: answer matching requests by running this skill itself (no model);
                                          # only for no-argument, non-risky status skills

    def __init__(self, ctx: SkillContext):
        self.ctx = ctx

    def run(self, **kwargs: Any) -> str:
        raise NotImplementedError

    def precheck(self, args: dict[str, Any]) -> str | None:
        """For risky skills: a reason this call can't (or mustn't) go ahead, checked BEFORE the user is asked to
        approve it (setup missing, made-up claims...). None = fine."""
        return None

    def is_risky(self, args: dict[str, Any]) -> bool:
        """Override for argument-dependent risk (e.g. file writes but not reads)."""
        return self.risky

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"{self.name}({', '.join(f'{k}={v!r}' for k, v in args.items())})"

    def schema(self) -> dict[str, Any]:
        # instance-level so a localized description (see localize_skill) reaches the model
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


def localize_skill(skill: "Skill", name: str) -> "Skill":
    """Make a skill speak the configured assistant name: replace the 'Jarvis' token in its (model-visible)
    description and (retrieval) keywords with `name`. No-op when the name is Jarvis. Sets instance attributes,
    leaving the class defaults untouched."""
    if name and name != "Jarvis":
        if "Jarvis" in skill.description:
            skill.description = skill.description.replace("Jarvis", name)
        if "Jarvis" in skill.keywords:
            skill.keywords = skill.keywords.replace("Jarvis", name)
    return skill


class SkillError(Exception):
    """Raise for expected failures; the message is shown to the model so it can adapt."""


REPORT_OPEN, REPORT_CLOSE = "[[REPORT]]", "[[/REPORT]]"


def report(text: str) -> str:
    """Mark a tool's result as a report the user must get word for word (e.g. 'published and shared'). The agent puts
    it at the top of its reply no matter how the model words things."""
    return f"{REPORT_OPEN}{text.strip()}{REPORT_CLOSE}"


def take_reports(text: str) -> tuple[str, list[str]]:
    """-> (text with the report markers removed, the reports inside them)."""
    import re
    found = re.findall(re.escape(REPORT_OPEN) + r"(.*?)" + re.escape(REPORT_CLOSE), text or "", re.S)
    clean = (text or "").replace(REPORT_OPEN, "").replace(REPORT_CLOSE, "")
    return clean, [f.strip() for f in found if f.strip()]
