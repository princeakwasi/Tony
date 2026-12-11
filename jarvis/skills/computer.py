"""Doing things on the computer at the user's word: install and uninstall apps, power (lock, sleep, restart, shut down),
volume and brightness, and typing / key presses into a window. Everything that changes something asks first."""
from __future__ import annotations

from .base import Skill, SkillError


def _winget():
    """The computer's app installer: winget on Windows, Homebrew on a Mac (same functions, same rows)."""
    import platform
    if platform.system() == "Darwin":
        from jarvis.integrations import brew
        if not brew.available():
            raise SkillError("Homebrew (the Mac's app installer) isn't on this Mac yet. Offer to set it up: run_shell "
                             f"visible=true with: {brew.INSTALL_HOMEBREW} (a Terminal window opens; it asks for the "
                             "Mac's password there, once). Then install the app again")
        return brew
    from jarvis.integrations import winget
    if not winget.available():
        raise SkillError("winget (Windows' app installer) isn't on this computer. It comes with Windows 10/11 as "
                         "'App Installer' from the Microsoft Store: ask the user to install or update that once")
    return winget


def _where() -> str:
    import platform
    return "in Applications (Launchpad)" if platform.system() == "Darwin" else "in the Start menu"


class InstallApp(Skill):
    name = "install_app"
    description = ("INSTALL an app/program on the computer (Windows: Microsoft's winget catalogue and the Store; Mac: "
                   "Homebrew): 'install VLC', 'install Zoom', 'get me Python'. Finds the exact package, shows it in the approval, "
                   "installs it silently. Use instead of telling the user to download installers.")
    keywords = "install app program software download setup get winget vlc zoom python chrome whatsapp"
    triggers = r"\b(install|reinstall|download and install)\b(?!.{0,20}\b(tools|update)\b)"
    parameters = {"type": "object", "properties": {
        "app": {"type": "string", "description": "the app's name, e.g. 'VLC', 'Zoom', 'Python 3.12', or a winget id"}},
        "required": ["app"]}
    risky = True

    def _find(self, app: str) -> dict:
        wg = _winget()
        rows = wg.search(app)
        pkg = wg.pick(app, rows)
        if pkg is None:
            raise SkillError(f"I couldn't find an app called '{app}' to install (the app catalogue has nothing by "
                             "that name). "
                             "Ask the user for the exact name, or the website it comes from")
        return pkg

    def describe_call(self, args: dict) -> str:
        try:
            p = self._find(args.get("app", ""))
            return (f"install {p['name']} (package {p['id']}, version {p.get('version') or '?'}, from "
                    f"{p.get('source') or 'winget'})")
        except SkillError:
            return f"install {args.get('app')}"

    def run(self, app: str) -> str:
        pkg = self._find(app)
        from jarvis import channels
        channels.progress(f"installing {pkg['name']} (a few minutes)")
        ok, what = _winget().install(pkg)
        if not ok:
            raise SkillError(f"{pkg['name']} wasn't installed: {what}")
        return f"{pkg['name']} is {what}." + (f" You'll find it {_where()}; say 'open " + pkg["name"] + "'."
                                              if what == "installed" else "")


# what Tony himself runs on: Python (any version), Git (his updates), winget itself
NEEDED = __import__("re").compile(r"^python\b|^python@|^python\.python|^git\b|^git\.git|app installer|"
                                  r"desktopappinstaller|^brew\b|homebrew|\bjarvis\b|\btony\b", __import__("re").I)


class UninstallApp(Skill):
    name = "uninstall_app"
    description = "UNINSTALL (remove) an app/program from the computer: 'uninstall WinRAR', 'remove Zoom'."
    keywords = "uninstall remove delete app program software get rid of"
    from jarvis.integrations.apps import APP_WORDS_RE as _APPS
    triggers = (r"\b(uninstall|un-install)\b|\b(remove|get rid of|delete)\b.{0,30}(\b(app|program|software)\b|"
                rf"\bfrom (my |the )?(computer|laptop|pc)\b|\b{_APPS}\b)")
    parameters = {"type": "object", "properties": {"app": {"type": "string", "description": "the installed app's name"}},
                  "required": ["app"]}
    risky = True

    def _find(self, app: str) -> dict:
        wg = _winget()
        pkg = wg.pick(app, wg.installed(app))
        if pkg is None:
            raise SkillError(f"'{app}' isn't in the list of installed apps. Call list_installed_apps to see the exact "
                             "names (on a Mac, apps dragged into Applications by hand aren't in it: those go to "
                             "the Bin from Finder)")
        return pkg

    def describe_call(self, args: dict) -> str:
        try:
            p = self._find(args.get("app", ""))
            return f"UNINSTALL {p['name']} (version {p.get('version') or '?'}) from this computer"
        except SkillError:
            return f"uninstall {args.get('app')}"

    def run(self, app: str) -> str:
        pkg = self._find(app)
        if NEEDED.search(pkg["name"]) or NEEDED.search(pkg["id"]):
            raise SkillError(f"{pkg['name']} is something I run on: removing it would break me (or my updates). Tell "
                             "the user that; if they really want it gone, they can remove it in Settings > Apps")
        ok, what = _winget().uninstall(pkg)
        if not ok:
            raise SkillError(f"{pkg['name']} wasn't removed: {what}")
        return f"{pkg['name']} is uninstalled."


class ListInstalledApps(Skill):
    name = "list_installed_apps"
    description = "List the apps installed on the computer (optionally only those matching a name), with versions."
    keywords = "installed apps programs list software versions which apps are installed"
    triggers = r"\b(installed|what apps|which apps|what programs)\b"
    parameters = {"type": "object", "properties": {"filter": {"type": "string", "default": ""}}}

    def run(self, filter: str = "") -> str:
        rows = _winget().installed(filter)
        if not rows:
            return "No installed apps match that." if filter else "I couldn't read the list of installed apps."
        return "Installed:\n" + "\n".join(f"- {r['name']} {r.get('version', '')}".rstrip() for r in rows[:80]) + (
            f"\n…and {len(rows) - 80} more" if len(rows) > 80 else "")


class ComputerPower(Skill):
    name = "computer_power"
    description = ("Lock the computer, put it to sleep, restart or shut it down (with a delay that can be cancelled), "
                   "sign out, or cancel a pending restart/shutdown.")
    keywords = "lock sleep restart reboot shut down shutdown turn off power off sign out log off cancel shutdown"
    triggers = r"\b(lock|sleep|restart|reboot|shut ?down|turn off|power off|sign out|log ?off)\b.{0,25}\b(computer|laptop|pc|it|screen|now|in)\b|\bcancel (the )?(shutdown|restart)\b"
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["lock", "sleep", "restart", "shutdown", "sign_out", "cancel"]},
        "delay_seconds": {"type": "integer", "minimum": 0, "maximum": 3600, "default": 60,
                          "description": "restart/shutdown: wait this long first (it can be cancelled meanwhile)"}},
        "required": ["action"]}

    def is_risky(self, args: dict) -> bool:
        return args.get("action") in ("sleep", "restart", "shutdown", "sign_out")

    def describe_call(self, args: dict) -> str:
        a, d = args.get("action"), args.get("delay_seconds", 60)
        if a in ("restart", "shutdown"):
            return (f"{'RESTART' if a == 'restart' else 'SHUT DOWN'} the computer in {d} seconds. Unsaved work in "
                    "open apps may be lost, and I stop too" + (" until the computer starts again" if a == "restart" else ""))
        if a == "sign_out":
            return "SIGN OUT of Windows now (open apps close, and I stop)"
        return f"{a} the computer"

    def run(self, action: str, delay_seconds: int = 60) -> str:
        from jarvis.integrations import control
        try:
            control.power(action, delay_seconds)
        except Exception as e:
            raise SkillError(f"couldn't {action}: {e}") from e
        return {"lock": "Locked the computer.", "sleep": "Putting the computer to sleep now.",
                "restart": f"The computer restarts in {delay_seconds} seconds (say 'cancel the restart' to stop it).",
                "shutdown": f"The computer shuts down in {delay_seconds} seconds (say 'cancel the shutdown' to stop it).",
                "sign_out": "Signing out of Windows.", "cancel": "Cancelled the pending restart/shutdown."}[action]


class SoundAndScreen(Skill):
    name = "sound_and_screen"
    description = "Change the computer's volume (up, down, mute, set to a %) or the laptop screen's brightness (%)."
    keywords = "volume louder quieter mute unmute sound brightness screen dim brighter"
    triggers = r"\b(volume|louder|quieter|mute|unmute|brightness|brighter|dimmer|dim the screen)\b"
    parameters = {"type": "object", "properties": {
        "what": {"type": "string", "enum": ["volume", "brightness"]},
        "action": {"type": "string", "enum": ["up", "down", "mute", "set"], "default": "set"},
        "level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "for set: 0-100"}},
        "required": ["what"]}

    def run(self, what: str, action: str = "set", level: int | None = None) -> str:
        from jarvis.integrations import control
        try:
            if what == "brightness":
                if level is None:
                    raise ValueError("say the brightness level (0-100)")
                return control.brightness(level).capitalize() + "."
            return control.volume(action, level).capitalize() + "."
        except Exception as e:
            raise SkillError(str(e)) from e


class KeyboardInput(Skill):
    name = "keyboard_input"
    description = ("Type text or press keys in a window, as if on the keyboard: 'type hello in Notepad', 'press "
                   "ctrl+s in Word', 'press enter'. Brings the named window to the front first.")
    keywords = "type text write into press key keyboard shortcut ctrl enter save hotkey"
    triggers = r"\b(type|write|press|hit)\b.{0,40}\b(in|into|on|key|keys|enter|ctrl|alt|shift|tab|esc)\b"
    parameters = {"type": "object", "properties": {
        "window": {"type": "string", "description": "the window to type into (app or words from its title); empty = "
                                                    "the one in front"},
        "text": {"type": "string", "description": "text to type"},
        "keys": {"type": "string", "description": "keys to press after the text, e.g. 'enter', 'ctrl+s', 'alt+f4'"}}}
    risky = True

    def describe_call(self, args: dict) -> str:
        bits = []
        if args.get("text"):
            bits.append(f"type “{str(args['text'])[:80]}”")
        if args.get("keys"):
            bits.append(f"press {args['keys']}")
        return " and ".join(bits or ["press nothing"]) + f" in {args.get('window') or 'the window in front'}"

    def run(self, window: str = "", text: str = "", keys: str = "") -> str:
        import time

        from jarvis.integrations import control
        from jarvis.integrations import screen_windows as sw
        if not (text or keys):
            raise SkillError("say what to type or which keys to press")
        target = "the window in front"
        if window:
            if not sw.supported():
                raise SkillError("typing into a window only works on Windows")
            best, _ = sw.match_window(window, sw.list_windows())
            if best is None:
                raise SkillError(f"no open window matches '{window}' (open it first with open_app)")
            if sw.is_tony(best):
                raise SkillError("that's my own window: I won't type into it")
            sw.bring_to_front(best)
            time.sleep(0.6)
            target = sw.describe(best)
        try:
            if text:
                control.type_text(text)
            for combo in [k for k in (keys or "").split(",") if k.strip()]:
                control.press(combo.strip())
                time.sleep(0.2)
        except Exception as e:
            raise SkillError(f"couldn't type: {e}") from e
        done = " and ".join(x for x in ((f"typed {len(text)} characters" if text else ""), (f"pressed {keys}" if keys else "")) if x)
        return f"Done: {done} in {target}."


class ClickOnScreen(Skill):
    name = "click_on_screen"
    description = ("CLICK something Tony can see in any window or on the screen, by describing it: 'the Stats link in "
                   "the Chrome window', 'the Save button in Word', 'OK in that dialog'. Tony brings the window forward, "
                   "finds the thing with the vision model and clicks it (double or right click too; scroll to see more). "
                   "For pages in TONY'S browser use browser_click instead (exact).")
    keywords = ("click press tap button link icon menu on screen window chrome app dialog ok save stats double click "
                "right click scroll mouse")
    triggers = r"\b(click|tap|double[- ]click|right[- ]click|press the|hit the)\b|\bscroll\b.{0,20}\b(down|up)\b"
    parameters = {"type": "object", "properties": {
        "target": {"type": "string", "description": "what to click, as seen: 'the Stats link in the left menu'"},
        "window": {"type": "string", "description": "the window it's in ('chrome', 'blogger', 'word', words from its "
                                                    "title); empty = the screen"},
        "monitor": {"type": "integer", "minimum": 1, "default": 1, "description": "screen to look at if no window"},
        "button": {"type": "string", "enum": ["left", "right"], "default": "left"},
        "double": {"type": "boolean", "default": False},
        "scroll": {"type": "integer", "description": "instead of clicking: scroll this many notches (negative = "
                                                     "down) over the window"}},
        "required": []}
    risky = True

    def precheck(self, args: dict) -> str | None:
        import re
        from jarvis import blogger_map as bm
        what = f"{args.get('target') or ''} {args.get('window') or ''}"
        if re.search(r"\bnew (blog )?(post|page)\b|\bcreate (a )?(new )?(blog )?post\b", what, re.I) \
                and not bm.may_create(getattr(self.ctx, "user_text", "") or ""):
            return bm.NO_CREATE
        return None

    def describe_call(self, args: dict) -> str:
        if args.get("scroll"):
            return f"scroll {'down' if int(args['scroll']) < 0 else 'up'} in {args.get('window') or 'the screen'}"
        kind = "double-click" if args.get("double") else ("right-click" if args.get("button") == "right" else "click")
        return f"{kind} {args.get('target')} in {args.get('window') or 'the screen'}"

    def run(self, target: str = "", window: str = "", monitor: int = 1, button: str = "left", double: bool = False,
            scroll: int = 0) -> str:
        from jarvis.integrations import control, pointer
        from jarvis.integrations import screen_windows as sw
        if scroll:
            if not sw.supported():
                raise SkillError("scrolling from here only works on Windows")
            win, _ = sw.match_window(window, sw.list_windows()) if window else (None, [])
            if window and win is None:
                raise SkillError(f"no open window matches '{window}'")
            x = y = None
            if win is not None:
                sw.bring_to_front(win)
                left, top, right, bottom = sw._rect(win["hwnd"])
                x, y = (left + right) // 2, (top + bottom) // 2
            control.scroll(int(scroll), x, y)
            return f"Scrolled {'down' if int(scroll) < 0 else 'up'} {abs(int(scroll))} notch(es)."
        if not (target or "").strip():
            raise SkillError("say what to click, as it looks on the screen")
        if self.ctx.router is None or not self.ctx.router.chains.get("vision"):
            raise SkillError("no vision model is set up, so I can't see where to click")
        try:
            got = pointer.click_on(self.ctx.router, target, window, monitor, button, double)
        except pointer.PointerError as e:
            raise SkillError(str(e)) from e
        extra = f" The window now shows: “{got['after']}”." if got["after"] else ""
        if got.get("changed") is False:
            return (f"I clicked “{got['clicked']}” in {got['where']}, but NOTHING on the screen changed afterwards, so "
                    "the click probably missed or that thing does nothing. Don't say it worked. Look again "
                    "(look_at_screen or send_screenshot), then click again with a more exact description, or tell the "
                    "user plainly that the click had no effect.")
        if got.get("changed"):
            extra += " The screen changed after the click."
        warn = (f" ({got['others']} other thing(s) looked similar: check with send_screenshot that it was the right "
                "one.)" if got["others"] else "")
        return (f"Clicked “{got['clicked']}” in {got['where']}.{extra}{warn} To show the user the result, use "
                "send_screenshot with that window.")
