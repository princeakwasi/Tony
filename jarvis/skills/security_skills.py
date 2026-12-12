from __future__ import annotations

from jarvis.security import audit_password, format_audit

from .base import Skill, SkillError


class PasswordStrength(Skill):
    name = "password_strength"
    description = ("Check a password: has it LEAKED in a known data breach ('has my password been leaked / pwned?'), how "
                   "crackable it is, whether it's on cracker wordlists, time to crack. For the user's OWN password, call "
                   "this WITHOUT a password: Tony asks for it privately (on Telegram the message is deleted, on the "
                   "dashboard it's a password box) so it never enters this chat. Never ask them to type a password in "
                   "chat. Only the first 5 characters of its SHA-1 hash leave the laptop. Does NOT attack anything.")
    keywords = "password strength weak crack crackable secure wifi network test audit breach pwned how strong"
    parameters = {
        "type": "object",
        "properties": {
            "password": {"type": "string", "description": "ONLY a sample the user already wrote in chat; leave out "
                                                         "for their own password (Tony asks privately)"},
            "check_breaches": {"type": "boolean", "default": True, "description": "look it up in breach data (k-anonymity)"},
        },
    }

    def run(self, password: str = "", check_breaches: bool = True) -> str:
        private = not password
        if private:                                      # their own password: asked privately, never via this chat
            from jarvis import channels
            password = channels.ask_secret("Send me the password to check. I check it on this laptop; only the first "
                                           "5 characters of its scrambled code (SHA-1) go to the breach database, "
                                           "never the password itself.", 300) or ""
            if not password:
                raise SkillError("I need the password to check it, and it can only be given privately (Telegram or "
                                 "the dashboard, not here); nobody sent it. Ask the user to try again from Telegram or "
                                 "the dashboard, or run `jarvis audit-password` on the laptop")
        try:
            report = format_audit(audit_password(password, check_breaches=check_breaches))
        except Exception as e:
            raise SkillError(f"couldn't audit the password: {e}") from e
        del password  # don't keep it around
        if private:
            return report + "\n\n(The password was given privately: it isn't in this chat, my memory or any log.)"
        return (report + "\n\nNote: for a password you actually use, run `jarvis audit-password` in the terminal instead, "
                "so it's typed at a hidden prompt and never saved in this chat.")
