"""'Update yourself': check GitHub for a newer Tony right now, install it and restart (instead of waiting for the
automatic check every few minutes)."""
from __future__ import annotations

import threading

from .base import Skill, SkillError


UPDATE_DIRECT = (
    r"\b(update|upgrade) (yourself|your ?self|tony|jarvis)\b"
    r"|^\W*(please\W+)?(update|upgrade)(\W+(now|please|sir))*\W*$"
    r"|\bself[- ]?update\b|\bare you up ?to ?date\b|\b(check|look) for (an? |new )?updates?\b"
    r"|\b(install|get|download) (the |your )?(latest|new|newest) (version|update)s?\b"
    r"|\b(update|upgrade) to the (latest|newest|new) version\b")
RESTART_DIRECT = r"\b(restart|reboot|reload|relaunch) (yourself|your ?self|tony|jarvis)\b|^\W*restart\W*$"


class UpdateTony(Skill):
    name = "update_yourself"
    description = ("Check for a newer version of Tony right now, install it and restart Tony (he also does this by "
                   "himself every few minutes). Also answers 'are you up to date?' and 'what version are you?'.")
    keywords = "update yourself update tony upgrade latest version new version self update refresh are you up to date"
    triggers = r"\bupdate (yourself|your ?self|tony|now)\b|\bself[- ]?update\b|\bup to date\b|\b(latest|new) version\b"
    # answered without the model (it once read "Update Tony" as a task called Tony and refused)
    direct = UPDATE_DIRECT
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis import updater
        root = updater.repo_root()
        if root is None:
            raise SkillError("this copy of Tony wasn't installed from GitHub, so it can't update itself")
        cfg = updater.settings(self.ctx.config or {})
        before = updater.subject(root)
        res = updater.check_and_apply(root, cfg["branch"], cfg["local_edits"],
                                      require_tests=cfg.get("require_tests", True))
        aside = updater.set_aside_words(updater.take_set_aside_note()) if res.get("set_aside") else ""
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
                    "by itself." + (f" {aside}" if aside else ""))
        return f"Downloaded the latest version: {now}. Close and start me again to use it." + (f" {aside}" if aside else "")


class RestartTony(Skill):
    name = "restart_yourself"
    description = "Restart Tony (close and start him again), e.g. after a setting change or when he seems stuck."
    keywords = "restart yourself restart tony reboot reload relaunch start again"
    triggers = RESTART_DIRECT
    direct = RESTART_DIRECT
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        restart = getattr(getattr(self.ctx, "app", None), "restart", None)
        if restart is None:
            return ("I can only restart myself when I was started with  jarvis dashboard . Close this window and start me "
                    "again to restart me.")
        threading.Timer(3, restart).start()   # after this reply is delivered
        return "Restarting now: I'll be back in a few seconds (the page refreshes by itself)."
