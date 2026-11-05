from __future__ import annotations

from jarvis.security import audit_password, format_audit

from .base import Skill, SkillError


class PasswordStrength(Skill):
    name = "password_strength"
    description = ("Check how crackable a password is (for the user's OWN network or accounts): entropy, whether it's on "
                   "public cracker wordlists, whether it's in known breaches, and estimated time to crack. Does NOT attack "
                   "anything. For a real secret, tell the user to run `jarvis audit-password` so it isn't logged.")
    keywords = "password strength weak crack crackable secure wifi network test audit breach pwned how strong"
    parameters = {
        "type": "object",
        "properties": {
            "password": {"type": "string", "description": "the password to assess"},
            "check_breaches": {"type": "boolean", "default": True, "description": "look it up in breach data (k-anonymity)"},
        },
        "required": ["password"],
    }

    def run(self, password: str, check_breaches: bool = True) -> str:
        if not password:
            raise SkillError("no password given")
        try:
            report = format_audit(audit_password(password, check_breaches=check_breaches))
        except Exception as e:
            raise SkillError(f"couldn't audit the password: {e}") from e
        del password  # don't keep it around
        return (report + "\n\nNote: for a password you actually use, run `jarvis audit-password` in the terminal instead, "
                "so it's typed at a hidden prompt and never saved in this chat.")
