"""'Check my school portal', 'any news on my courses?', 'my portal is elearning.myuni.edu', 'check it every morning'."""
from __future__ import annotations

from jarvis import channels

from .base import Skill, SkillError

TRIGGERS = (r"\b(school|uni|university|college|campus|student) ?(portal|site|website|page|system)\b|\bportal\b|"
            r"\b(moodle|canvas|blackboard|google classroom|e-?learning|lms|vle)\b|\b(my|the) (courses?|modules?|"
            r"lectures?|classes|assignments?|grades|results)\b|\bcourse (news|updates?|announcements?)\b"
            r"|\b(assignments?|coursework|homework|semester|lecturers?|tutorials?|mid-?sem|exam timetable)\b")


class SchoolPortal(Skill):
    name = "school_portal"
    description = ("The user's SCHOOL PORTAL: open it in Tony's Edge window (where they're signed in), read the news, "
                   "announcements and course updates (assignments, grades, materials, events) and report them, "
                   "marking what's NEW since the last check. action=set_portal saves its address; action=daily sets a "
                   "time for an automatic daily check ('07:30', or 'off'). Never guess what's on the portal.")
    keywords = ("school portal university college student courses course updates announcements news assignments grades "
                "results lectures moodle canvas blackboard classroom elearning semester")
    triggers = TRIGGERS
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["check", "set_portal", "daily"], "default": "check"},
        "url": {"type": "string", "description": "set_portal: the portal's web address"},
        "name": {"type": "string", "description": "set_portal: what to call it, e.g. 'KNUST portal'"},
        "time": {"type": "string", "description": "daily: 'HH:MM' for the daily check, or 'off'"},
        "all": {"type": "boolean", "default": False, "description": "check: list everything, not only what's new"}}}

    def run(self, action: str = "check", url: str = "", name: str = "", time: str = "", all: bool = False) -> str:
        import json
        import re

        from jarvis import school
        mem = self.ctx.memory
        if mem is None:
            raise SkillError("no memory to keep the portal in")
        if action == "set_portal":
            try:
                p = school.set_portal(mem, url, name)
            except ValueError as e:
                raise SkillError(str(e)) from e
            return (f"Saved: {p['name']} ({p['url']}). Say 'check my school portal' and I'll read it (the first time, "
                    "sign in to it once in my Edge window).")
        if action == "daily":
            t = (time or "").strip().lower()
            if t in ("off", "stop", "none", ""):
                mem.kv_set(school.AUTO, "")
                return "The daily portal check is off."
            m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t)
            if not m:
                raise SkillError("give the time like 07:30 or 7am")
            hh, mm = int(m.group(1)), int(m.group(2) or 0)
            if m.group(3):                                   # 7am / 7pm
                hh = hh % 12 + (12 if m.group(3) == "pm" else 0)
            if not (0 <= hh < 24 and 0 <= mm < 60):
                raise SkillError("that isn't a time of day")
            mem.kv_set(school.AUTO, json.dumps({"time": f"{hh:02d}:{mm:02d}"}))
            if not school.portal(mem, self.ctx.config).get("url"):
                return f"I'll check every day at {hh:02d}:{mm:02d}, once you tell me the portal's address."
            return (f"Every day at {hh:02d}:{mm:02d} I'll check your portal and message you only when there's something "
                    "new (while I'm running).")
        try:
            res = school.check(self.ctx, say=channels.progress)
        except Exception as e:
            raise SkillError(f"couldn't read the portal: {e}") from e
        from .base import report
        return report(school.report(res, only_new=False) if not all else school.report({**res, "new": []}))
