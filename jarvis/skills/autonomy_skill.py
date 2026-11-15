"""'Do it yourself when I don't answer' / 'always wait for me': the user's own switch for Tony's autonomy."""
from __future__ import annotations

from jarvis import autonomy

from .base import Skill, SkillError


class MyAutonomy(Skill):
    name = "my_autonomy"
    description = ("Autonomy setting for unanswered APPROVALS (user asleep or away): status; on = ordinary actions "
                   "proceed after some minutes without an answer, and Tony repairs his own workings himself; off = "
                   "always wait for a yes. Also the minutes and quiet hours (no approval calls at night). Some actions "
                   "always need a real yes.")
    keywords = "autonomy approval approvals asleep away unanswered proceed quiet hours permission"
    triggers = (r"\b(when|if|while) i(?:'m| am)? (don'?t|do not|can'?t|cannot) (answer|reply|respond)\b|\b(asleep|sleeping)\b"
                r".{0,40}\b(approv|answer|yes)|\balways wait for (me|my)\b|\bwithout (my )?(approval|permission|asking)\b|"
                r"\bquiet hours\b|\bdon'?t (call|ring) me (at night|while i)")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["status", "on", "off"], "default": "status"},
        "minutes": {"type": "number", "minimum": 1, "maximum": 180,
                    "description": "action=on: how long to wait for an answer before going ahead"},
        "quiet_hours": {"type": "string", "description": "e.g. '23:00-07:00' (no calls about approvals then); "
                                                         "'none' to remove"},
        "self_repair": {"type": "string", "enum": ["auto", "ask"],
                        "description": "auto = fix problems with his own workings by himself; ask = ask first"}}}

    def run(self, action: str = "status", minutes: float | None = None, quiet_hours: str = "",
            self_repair: str = "") -> str:
        from jarvis.config import set_user_setting
        cfg = self.ctx.config if self.ctx.config is not None else {}
        a = cfg.setdefault("autonomy", {})
        changes: dict = {}
        if action == "on":
            changes["when_no_answer"] = "proceed"
            if self_repair == "":
                changes["self_repair"] = "auto"
        elif action == "off":
            changes["when_no_answer"] = "wait"
            if self_repair == "":
                changes["self_repair"] = "ask"
        if minutes:
            changes["no_answer_minutes"] = max(1, min(int(minutes), 180))
        if quiet_hours:
            q = "" if quiet_hours.strip().lower() in ("none", "off", "no") else quiet_hours.strip()
            import re
            if q and not re.fullmatch(r"\d{1,2}:?(\d{2})?\s*-\s*\d{1,2}:?(\d{2})?", q):
                raise SkillError("say the quiet hours like '23:00-07:00'")
            changes["quiet_hours"] = q
        if self_repair:
            changes["self_repair"] = self_repair
        for k, v in changes.items():
            a[k] = v
            try:
                set_user_setting(f"autonomy.{k}", str(v))  # kept after a restart
            except Exception:
                pass
        head = "Done. " if changes else ""
        return head + autonomy.describe(autonomy.settings(cfg)) + "\n(Tell the user this as it is.)"
