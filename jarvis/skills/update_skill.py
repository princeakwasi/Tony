"""'Update yourself': check GitHub for a newer Tony right now, install it and restart (instead of waiting for the
automatic check every few minutes)."""
from __future__ import annotations

import threading

from .base import Skill, SkillError


class UpdateTony(Skill):
    name = "update_yourself"
    description = ("Check for a newer version of Tony right now, install it and restart Tony (he also does this by "
                   "himself every few minutes). Also answers 'are you up to date?' and 'what version are you?'.")
    keywords = "update yourself upgrade latest version new version self update refresh are you up to date"
    triggers = r"\bupdate (yourself|your ?self|tony|now)\b|\bself[- ]?update\b|\bup to date\b|\b(latest|new) version\b"
    direct = r"\bupdate (yourself|your ?self)\b|\bself[- ]?update\b|\bare you up ?to ?date\b"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis import updater
        root = updater.repo_root()
        if root is None:
            raise SkillError("this copy of Tony wasn't installed from GitHub, so it can't update itself")
        cfg = updater.settings(self.ctx.config or {})
        before = updater.subject(root)
        res = updater.check_and_apply(root, cfg["branch"])
        watcher = getattr(getattr(self.ctx, "app", None), "update_watcher", None)
        pending = watcher is not None and updater.head(root) != watcher.running
        if not res.get("updated") and not pending:
            reason = res.get("reason", "")
            if reason == "up to date":
                return f"I'm already on the latest version ({before})."
            return f"I couldn't update: {reason}."
        now = updater.subject(root)
        if watcher is not None:
            threading.Timer(4, watcher.poll_once).start()   # after this reply is delivered: restart into the new code
            return (f"Updated to the latest version: {now}. I'm restarting in a few seconds; the page will refresh "
                    "by itself.")
        return f"Downloaded the latest version: {now}. Close and start me again to use it."
