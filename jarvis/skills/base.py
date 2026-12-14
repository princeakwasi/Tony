"""Skill contract. A skill is a class with a name, a description the model reads, a JSON-schema
for its arguments, and a run() that returns text for the model to observe."""
from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import Any, ClassVar

# What the user asked, PER TASK: several tasks can run at once (each in its own thread), and a tool must check what
# ITS task's user asked (e.g. 'close it' in one task mustn't let another task close windows).
_USER_TEXT: contextvars.ContextVar[str] = contextvars.ContextVar("jarvis_user_text", default="")
_TASK_TEXT: contextvars.ContextVar[str] = contextvars.ContextVar("jarvis_task_text", default="")


@dataclass
class SkillContext:
    """Shared services handed to every skill at construction time."""
    config: dict[str, Any] = field(default_factory=dict)
    memory: Any = None  # jarvis.memory.MemoryStore
    router: Any = None  # jarvis.llm.Router, for skills that need a model (e.g. vision)
    ask: Any = None     # callable(question, options) -> answer; None when no human is available
    registry: Any = None  # jarvis.skills.SkillRegistry, for skills that register new skills (self-extension)

    # the user's message being handled now (set by the agent; per task): tools check what was asked
    @property
    def user_text(self) -> str:
        return _USER_TEXT.get()

    @user_text.setter
    def user_text(self, v: str) -> None:
        _USER_TEXT.set(v or "")

    def run_tool(self, name: str, arguments: dict | None = None, /, **args: Any) -> str:
        """self.ctx.run_tool(...) inside a skill: the same as self.run_tool(...) of the skill that called it (so a
        tool that changes things still needs a risky skill, and the user's yes)."""
        caller = _calling_skill()
        if caller is None or caller.ctx is not self:
            caller = _Anonymous(self)
        return caller.run_tool(name, arguments, **args)

    # the whole instruction: the active task plus this follow-up (same as user_text if new)
    @property
    def task_text(self) -> str:
        return _TASK_TEXT.get()

    @task_text.setter
    def task_text(self, v: str) -> None:
        _TASK_TEXT.set(v or "")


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

    # Shortcuts a self-written skill may reach for (self.config, self.memory...): the same as self.ctx.<name>. Only
    # used when the skill has no attribute of its own by that name, so no built-in skill is affected.
    CTX_SHORTCUTS: ClassVar[frozenset] = frozenset({"config", "memory", "router", "registry", "ask"})

    # Other names a self-written skill has used for these: self.context is self.ctx (run_skill is run_tool, below).
    SELF_ALIASES: ClassVar[frozenset] = frozenset({"context"})

    def __getattr__(self, name: str) -> Any:
        if name in Skill.CTX_SHORTCUTS and "ctx" in self.__dict__:
            return getattr(self.ctx, name)
        if name == "context" and "ctx" in self.__dict__:
            return self.ctx
        raise AttributeError(f"'{type(self).__name__}' has no attribute '{name}'")

    def run_tool(self, name: str, arguments: dict | None = None, /, **args: Any) -> str:   # positional: a tool may
        """Run another of Tony's tools from inside a skill, e.g. self.run_tool("fix_problems", action="fix") (the
        arguments may also come as one dict: self.run_tool("fix_problems", {"action": "fix"})). A tool that changes
        things (risky) may only be run by a skill that is itself risky, so the user still approves."""
        if arguments is not None and not isinstance(arguments, dict):            # take `name`/`arguments` itself
            raise SkillError("run_tool takes the tool's name, then its arguments as name=value (or one dict)")
        args = {**(arguments or {}), **args}
        reg = getattr(self.ctx, "registry", None)
        other = reg.get(name) if reg is not None else None
        if other is None:
            import difflib
            names = sorted(getattr(reg, "skills", {}) or {})
            near = difflib.get_close_matches(str(name), names, n=4, cutoff=0.5)
            raise SkillError(f"there's no tool called '{name}'" + (f" (did you mean: {', '.join(near)}?)" if near
                                                                    else ""))
        if other is self or name == getattr(self, "name", None):
            raise SkillError("a skill can't run itself")
        if name in NOT_FROM_SKILLS:
            raise SkillError(f"'{name}' can't be run from inside a skill")
        if other.is_risky(args) and not getattr(self, "risky", False):
            raise SkillError(f"'{name}' changes things, so it needs the user's approval: set risky = True on this "
                             "skill (the user then approves each run of it)")
        return other.run(**args)

    def run_skill(self, name: str, arguments: dict | None = None, /, **args: Any) -> str:
        """The same as run_tool (a name self-written skills have used for it)."""
        return self.run_tool(name, arguments, **args)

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


# tools a skill must never run for itself: writing/removing skills (a skill rewriting skills goes unreviewed)
NOT_FROM_SKILLS = frozenset({"create_skill", "remove_custom_skill"})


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


def closing_refused(ctx, what: str = "close anything") -> str | None:
    """Tony closes windows, apps or his browser ONLY when the user's current message asks for it. -> why not, or None.
    (He once 'fixed' a slow page by closing every Edge window, and kept going after 'Don't close anything'.)"""
    import re as _re
    text = getattr(ctx, "user_text", "") or ""
    if not text:
        return None                                    # no chat message (a scheduled job, a test): nothing to check
    if _re.search(r"\b(don'?t|do not|never|stop|no)\b[^.!?\n]{0,25}\b(close|shut|kill|quit|exit)", text, _re.I):
        return (f"the user told you NOT to close anything, so don't {what}. If a page seems stuck, open it again with "
                "browse_web (it reconnects by itself), and never ask them to reopen it")
    if not _re.search(r"\b(close|quit|exit|kill|shut|end task|force)\b", text, _re.I):
        return (f"the user didn't ask you to {what}: never close windows, apps or the browser on your own. If a page "
                "seems stuck, open it again with browse_web (it reconnects by itself); never ask them to reopen it")
    return None


def _calling_skill() -> "Skill | None":
    """The skill whose code is running this call (the nearest `self` that is a Skill, up the call stack)."""
    import sys
    f = sys._getframe(2)
    for _ in range(40):
        if f is None:
            return None
        me = f.f_locals.get("self")
        if isinstance(me, Skill):
            return me
        f = f.f_back
    return None


class _Anonymous(Skill):
    """Stands in for 'a skill' when run_tool is called from outside any skill: never risky."""
    name = "(a skill)"
    description = ""


def run_tool(name: str, arguments: dict | None = None, /, **args: Any) -> str:
    """`from jarvis.skills.base import run_tool` (or kit.run_tool) inside a skill: the same as self.run_tool(...)."""
    caller = _calling_skill()
    if caller is None:
        raise SkillError("run_tool works inside a skill's run(): call self.run_tool(\"tool_name\", arg=value)")
    return caller.run_tool(name, arguments, **args)
