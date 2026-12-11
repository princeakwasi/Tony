"""Minimise, maximise, restore, bring forward or close windows on the computer ("minimise Chrome", "close the
Downloads folder", "maximise Word", "minimise everything"). Windows only; closing asks first."""
from __future__ import annotations

from .base import Skill, SkillError

ACTIONS = ["minimize", "maximize", "restore", "focus", "close", "minimize_all", "close_all", "list"]
WORDS = {"minimize": "Minimised", "maximize": "Maximised", "restore": "Restored", "focus": "Brought forward",
         "close": "Closed"}


def _windows():
    from jarvis.integrations import screen_windows as sw
    if not sw.supported():
        raise SkillError("I can only control windows on Windows")
    return sw, [w for w in sw.list_windows() if w.get("class") not in sw.SHELL_CLASSES]


class ControlWindow(Skill):
    name = "control_window"
    description = ("Minimise, maximise, restore, bring to the front or CLOSE a window on the computer: an app, a folder, "
                   "the command line, a browser ('minimise Chrome', 'close the Downloads folder', 'maximise Word'). "
                   "minimize_all shows the desktop; close_all closes every open window except Tony's own; list shows "
                   "what's open. Closing is like clicking X: an app with unsaved work still asks to save.")
    keywords = ("minimize minimise maximize maximise restore close window app folder hide show desktop bring front "
                "close everything close all windows shut")
    triggers = (r"\b(minimi[sz]e|maximi[sz]e|restore|un-?minimi[sz]e)\b|\bclose\b.{0,40}\b(window|folder|app|program|"
                r"chrome|edge|browser|explorer|command|cmd|terminal|word|excel|notepad|tab|everything|all|it|that)\b"
                r"|\bshow (me )?(the )?desktop\b|\bbring\b.{0,30}\b(front|forward|up)\b|\bwhat windows\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ACTIONS},
        "window": {"type": "string", "description": "which window: an app ('chrome', 'word'), 'command line', a folder "
                                                    "name, or words from its title (not needed for minimize_all, "
                                                    "close_all, list)"}},
        "required": ["action"]}

    def is_risky(self, args: dict) -> bool:          # closing can't be undone: ask first
        return args.get("action") in ("close", "close_all")

    def precheck(self, args: dict) -> str | None:
        from .base import closing_refused
        if args.get("action") in ("close", "close_all"):
            return closing_refused(self.ctx, "close windows")
        return None

    def describe_call(self, args: dict) -> str:
        if args.get("action") == "close_all":
            try:
                sw, wins = _windows()
                names = [sw.describe(w) for w in wins if not sw.is_tony(w)]
                return ("close ALL these windows (apps with unsaved work will ask to save):\n  "
                        + "\n  ".join(names[:25]) + ("\n  …" if len(names) > 25 else ""))
            except SkillError:
                return "close all open windows"
        return f"{args.get('action')} the window: {args.get('window') or '?'}"

    def run(self, action: str, window: str = "") -> str:
        if action not in ACTIONS:
            raise SkillError(f"action must be one of: {', '.join(ACTIONS)}")
        sw, wins = _windows()
        if action == "list":
            return ("Open windows:\n" + "\n".join(f"- {sw.describe(w)}" + (" (minimised)" if w.get("minimized") else "")
                                                   for w in wins)) if wins else "No windows are open."
        if action in ("minimize_all", "close_all"):
            todo = [w for w in wins if not (action == "close_all" and sw.is_tony(w))]
            if action == "minimize_all":
                todo = [w for w in todo if not w.get("minimized")]
            done, failed = [], []
            for w in todo:
                try:
                    sw.window_action(w, "minimize" if action == "minimize_all" else "close")
                    done.append(sw.describe(w))
                except Exception as e:
                    failed.append(f"{sw.describe(w)} ({e})")
            if action == "minimize_all":
                return f"Minimised {len(done)} window(s): the desktop is showing." + (
                    f" Couldn't minimise: {'; '.join(failed)}" if failed else "")
            return (f"Asked {len(done)} window(s) to close: " + "; ".join(done[:15])
                    + ". Any with unsaved work will be showing a 'save?' question on the screen."
                    + (f" Couldn't close: {'; '.join(failed)}" if failed else "")
                    + " (I left my own windows open.)")
        if not (window or "").strip():
            raise SkillError("say which window (an app, a folder, 'command line' or words from its title)")
        best, hits = sw.match_window(window, wins)
        if best is None:
            names = "; ".join(sw.describe(w) for w in wins[:15]) or "none"
            raise SkillError(f"no open window matches '{window}'. Open windows: {names}")
        if action == "close":
            top = sw.score(window, best)
            tied = [w for w in hits if sw.score(window, w) == top]
            if len(tied) > 1:
                raise SkillError(f"{len(tied)} windows match '{window}': " + "; ".join(sw.describe(w) for w in tied[:8])
                                 + ". Ask the user which one (words from its title) before closing any.")
            if sw.is_tony(best):
                raise SkillError(f"{sw.describe(best)} is my own window: closing it would switch me off. Tell the "
                                 "user that; if they really want me closed, they can close it themselves.")
        try:
            sw.window_action(best, action)
        except Exception as e:
            raise SkillError(f"couldn't {action} {sw.describe(best)}: {e}") from e
        extra = " If it had unsaved work, it's asking on the screen whether to save." if action == "close" else ""
        return f"{WORDS[action]} {sw.describe(best)}.{extra}"


class CloseApp(Skill):
    name = "close_app"
    description = ("CLOSE (quit) an app completely: all its windows are closed like clicking X (unsaved work still gets "
                   "its 'save?' question; on a Mac the app is asked to Quit, like Cmd+Q). Apps that keep running in the system tray (WhatsApp, Spotify, Telegram...) "
                   "are only stopped completely with force=true. Use for 'close WhatsApp', 'quit Spotify', 'close "
                   "Chrome'. For one window only, use control_window.")
    keywords = "close quit exit app application program completely shut down stop whatsapp spotify chrome word"
    from jarvis.integrations.apps import APP_WORDS_RE as _APPS
    triggers = rf"\b(close|quit|exit|shut)\b.{{0,20}}\b{_APPS}\b|\bforce (close|quit)\b"
    parameters = {"type": "object", "properties": {
        "app": {"type": "string", "description": "the app's name, e.g. 'WhatsApp', 'Spotify', 'Word'"},
        "force": {"type": "boolean", "default": False,
                  "description": "also stop it if it keeps running in the background (and frozen apps)"}},
        "required": ["app"]}
    risky = True                                   # closing can lose work: ask first

    def precheck(self, args: dict) -> str | None:
        from .base import closing_refused
        return closing_refused(self.ctx, f"close {args.get('app') or 'apps'}")

    def describe_call(self, args: dict) -> str:
        return (f"close {args.get('app')} completely" + (" (and force-stop it if it keeps running)" if args.get("force")
                                                         else " (its windows, like clicking X)"))

    def run(self, app: str, force: bool = False) -> str:
        from jarvis.integrations.apps import close_app
        try:
            res = close_app(app, force=bool(force))
        except Exception as e:
            raise SkillError(f"couldn't close {app}: {e}") from e
        if not res["found"]:
            return f"{app} isn't open."
        parts = []
        if res["windows"] and res.get("how") == "quit":
            parts.append(f"quit {app} (like Cmd+Q)")
        elif res["windows"]:
            parts.append(f"closed {res['windows']} window(s) of {app}")
        if res["stopped"]:
            parts.append(f"stopped {app} completely")
        out = ("Done: " + " and ".join(parts) + ".") if parts else f"Asked {app} to close."
        if res["still_running"]:
            out += (f" It's still running in the background ({', '.join(res['still_running'])}), e.g. in the system tray / "
                    "menu bar or waiting on a 'save?' question. Say 'force close " + app + "' to stop it completely.")
        return out
