"""'Check my security' / 'am I safe': Tony audits his own safety posture and the laptop's basics, and reports fixes."""
from __future__ import annotations

from jarvis import safety_audit

from .base import Skill, SkillError


class SecurityCheck(Skill):
    name = "security_check"
    description = ("Tony checks HIS OWN security and the laptop's basics — keys that could leak, approvals turned off, "
                   "actions that run unattended, updates, Telegram pairing, the firewall, disk encryption, screen "
                   "lock — and reports each with the one fix. action='check' lists them; 'fix' applies the few safe "
                   "ones that only touch his own files (each asks approval), the rest are yours to decide. Use for "
                   "'check my security', 'am I safe', 'any security risks', 'are my keys safe'.")
    keywords = ("security safe risk vulnerable protect keys secret leak exposed firewall encryption lock approval "
                "unattended audit hardening safeguard privacy")
    triggers = (r"\b(security|safety) (check|audit|scan|review)\b|\bam i (safe|secure|protected)\b|"
                r"\b(any|my) (security|safety) (risk|issue|problem|hole|vulnerab)\w*|\bare my (keys|secrets|passwords?) safe\b|"
                r"\bcheck (my|your) security\b|\bhow (safe|secure) (am i|are you)\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["check", "fix"], "default": "check"}}}

    def _app(self):
        app = getattr(self.ctx, "app", None)
        if app is None:
            raise SkillError("I can only check security while I'm running normally (start me with the Tony icon)")
        return app

    def is_risky(self, args: dict) -> bool:
        return False                        # the fixable items ask their own approval, one by one

    def run(self, action: str = "check") -> str:
        from jarvis import repair, safety_audit as sa
        problems = sa.find(self._app())
        if action != "fix":
            return sa.describe(problems) + "\n(Tell the user this report as it is.)"
        fixable = [p for p in problems if p.fixable]
        if not fixable:
            return (sa.describe(problems) + "\n(Nothing here is something I can safely fix myself: tell the user the "
                    "fixes are theirs to make.)")
        from jarvis import channels
        done = []
        for p in fixable:                   # each safe fix asks approval through the normal path
            if channels.confirm(p.fix):
                done.append(p)
        if not done:
            return "Okay, I changed nothing. " + sa.describe(problems)
        results = repair.fix(done)
        return repair.report(results, problems) + "\n(Tell the user this report as it is.)"
