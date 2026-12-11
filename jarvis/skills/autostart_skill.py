"""'Start automatically when I turn on the laptop' / 'don't start by yourself' / 'do you start with Windows?'."""
from __future__ import annotations

from .base import Skill, SkillError

TRIGGERS = (r"\bauto[- ]?(start|run|launch|open)\w*"
            r"|\b(start|open|launch|run|load)(ing)?\b[^.?!\n]{0,40}\b(automatically|by (yourself|itself|himself)|on "
            r"(your|its|his) own)\b"
            r"|\b(start|open|launch|run|load)\w*\b[^.?!\n]{0,40}\b(when(ever)?|every ?time|each time|as soon as)\b"
            r"[^.?!\n]{0,30}\b(turn|switch|power|boot|log|sign)\w*"
            r"|\bwith windows\b|\bstart ?up (apps?|programs?|folder)\b|\blogin items?\b")


class StartWithWindows(Skill):
    name = "start_with_windows"
    description = ("Whether you start by yourself when the user turns on the computer and signs in (Windows or Mac), "
                   "and switching it: action='on' (start automatically), 'off' (don't), 'status' (do you?).")
    keywords = ("auto start automatically startup boot turn on laptop computer machine sign in log in with windows "
                "startup apps launch by yourself mac login items")
    triggers = TRIGGERS
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["on", "off", "status"], "default": "status"}}}

    def run(self, action: str = "status") -> str:
        from jarvis import autostart
        from jarvis.config import set_user_setting
        if not autostart.supported():
            return ("Starting by myself with the computer only works on Windows and Mac so far; on this computer, "
                    "start me yourself.")
        mac = autostart.mac()
        signin = "sign in to your Mac" if mac else "sign in to Windows"
        listed = ("'setup.command' in System Settings > General > Login Items" if mac else
                  "'Tony' in Task Manager > Startup apps")
        if action in ("on", "off"):
            on = action == "on"
            set_user_setting("startup.with_windows", "true" if on else "false")    # survives updates
            (self.ctx.config or {}).setdefault("startup", {})["with_windows"] = on
            if not on:
                if not autostart.disable():
                    raise SkillError(f"couldn't remove {autostart.shortcut()}")
                return "Done: I won't start by myself any more. Start me with the Tony icon on your Desktop."
            if not autostart.enable():
                raise SkillError(f"couldn't create the startup entry in {autostart.startup_dir()}")
            autostart.switch_on_in_windows()                               # they asked: undo a switch-off
            return (f"Done: from now on I start by myself whenever you turn on the computer and {signin}: "
                    "without opening a browser tab (double-click the Tony icon to see my page). I'm "
                    f"{listed}. I can't start before you sign in: I work on your desktop, which only exists "
                    "once you're signed in."
                    + (" The Mac may show a notice that a background item was added: that's me." if mac else ""))
        st = autostart.status()
        if not st["on"]:
            return "No: I don't start by myself. Say 'start automatically when I turn on the computer' and I will."
        if st["blocked"]:
            off_where = "in the Mac's launch settings" if mac else "in Task Manager > Startup apps"
            return (f"I'm set to start by myself, but 'Tony' is switched off {off_where}, so the computer won't "
                    "start me. Say 'start automatically' and I'll switch it back on.")
        if not st["current"]:
            return (f"Something called Tony starts when you sign in, but it runs {st['target'] or 'something else'}, "
                    "not this copy of me. Say 'start automatically' and I'll point it at me.")
        return (f"Yes: I start by myself whenever you turn on the computer and {signin} (no browser tab). I'm "
                f"{listed}.")
