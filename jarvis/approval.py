"""Approval policy: which tool calls must the user confirm before they run.

Tony always runs with the user's full privileges (no sandbox); the confirmation prompt is the control. Modes:
  all      -- confirm every tool call (maximum caution)
  actions  -- confirm only side-effecting/outward calls (a skill's risky flag), the sensible default
  none     -- confirm nothing

`allow` lists tools that never prompt (even in `all` mode), to cut fatigue on trusted read-only skills.
`always_ask` forces a prompt for named tools even in `actions` mode.
FLOOR tools always prompt unless explicitly in `allow`, so a careless `none`/`all`+allow can't hand over shell,
code execution, email or self-modification unsupervised.
"""
from __future__ import annotations

MODES = ("all", "actions", "none")
FLOOR = frozenset({"run_shell", "run_python", "send_email", "delete_file", "create_skill", "remove_custom_skill"})


class ApprovalPolicy:
    def __init__(self, mode: str = "actions", allow=(), always_ask=()):
        self.mode = mode if mode in MODES else "actions"
        self.allow = frozenset(allow or ())
        self.always_ask = frozenset(always_ask or ())

    @classmethod
    def from_config(cls, cfg: dict) -> "ApprovalPolicy":
        a = cfg.get("approval", {}) or {}
        return cls(a.get("mode", "actions"), a.get("allow", []), a.get("always_ask", []))

    def needs(self, name: str, skill, args: dict) -> bool:
        """True if this call must be confirmed before running."""
        if name in FLOOR:
            return name not in self.allow
        if name in self.allow:
            return False
        if self.mode == "all":
            return True
        if self.mode == "none":
            return False
        return skill.is_risky(args) or name in self.always_ask  # mode == actions

    def describe(self) -> str:
        bits = [f"approval mode: {self.mode}"]
        if self.allow:
            bits.append(f"always allowed: {', '.join(sorted(self.allow))}")
        if self.always_ask:
            bits.append(f"always ask: {', '.join(sorted(self.always_ask))}")
        return "; ".join(bits)
