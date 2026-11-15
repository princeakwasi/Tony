"""'Fix it' / 'fix yourself': Tony finds his own problems, fixes them with the user's approval, checks each fix
worked, and reports back."""
from __future__ import annotations

import time

from jarvis import repair

from .base import Skill, SkillError


class FixProblems(Skill):
    name = "fix_problems"
    description = ("Tony REPAIRS HIMSELF. action='find': what is wrong right now, what he can fix himself and what only "
                   "the user can. action='fix': fix them (it asks the user's approval itself, showing exactly what will "
                   "be done), check each fix really worked, and report: fixed / still there / needs you. Use whenever "
                   "something of Tony's is broken or keeps failing (updates blocked, a model switched off, drafts "
                   "stuck, Edge window closed, a missing part, low disk, Google sign-in), and for 'fix it', 'fix "
                   "yourself', 'fix them'. Don't only report a problem you can fix: fix it.")
    keywords = ("fix repair yourself problems issues broken not working fix it fix them what is wrong heal recover "
                "self repair stuck failing")
    triggers = (r"\bfix (them|it|that|those|this|everything|yourself|the (problems?|issues?|errors?)|all( of them)?|"
                r"what you can)\b|\brepair (yourself|it|them)\b|\bwhat(?:'s| is|’s) wrong with you\b|"
                r"\b(any|what) (problems?|issues?) (do you have|with you)\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["find", "fix"], "default": "find"},
        "which": {"type": "string", "description": "action=fix: which problems ('all', or words like 'updates', "
                                                   "'the blog one'); default all he can fix"}}}

    _cache: tuple[float, list] = (0.0, [])

    def _problems(self, fresh: bool = False) -> list:
        app = getattr(self.ctx, "app", None)
        if app is None:
            raise SkillError("I can only check and repair myself while I'm running normally (start me with the Tony icon)")
        at, found = FixProblems._cache
        if fresh or time.time() - at > 90:
            found = repair.find(app, self.ctx)
            FixProblems._cache = (time.time(), found)
        return found

    def is_risky(self, args: dict) -> bool:
        if args.get("action") != "fix":
            return False
        try:                                        # nothing he can fix: no approval question to ask
            return bool(repair.select(self._problems(), args.get("which") or ""))
        except SkillError:
            return False

    def describe_call(self, args: dict) -> str:
        try:
            todo = repair.select(self._problems(), args.get("which") or "")
        except SkillError:
            todo = []
        return "fix these problems, then check each one and report back:\n" + repair.plan(todo)

    def run(self, action: str = "find", which: str = "") -> str:
        if action != "fix":
            return repair.describe(self._problems(fresh=True)) + "\n(Tell the user this as it is.)"
        found = self._problems()
        todo = repair.select(found, which)
        if not todo:
            need = [p for p in found if not p.fixable]
            if not found:
                return "I checked myself and found nothing that needs fixing. (Tell the user exactly this.)"
            if need and not which:
                return repair.describe(found) + "\n(Nothing here is something you can fix yourself: tell the user this.)"
            return f"No problem I can fix matches '{which}'. " + repair.describe(found)
        from jarvis import channels
        results = repair.fix(todo, progress=channels.progress)
        FixProblems._cache = (0.0, [])
        return repair.report(results, found) + "\n(Tell the user this report as it is; add nothing that isn't in it.)"
