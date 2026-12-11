"""Open and close apps by the name people use ("open WhatsApp", "close Spotify").

Opening (Windows): a short list of everyday names -> their program; then every app in the Start menu, desktop
programs and Store apps alike (PowerShell's Get-StartApps, opened through shell:AppsFolder); then the Start menu
shortcut files; then whatever Windows itself can start by that name. macOS: everyday names -> the Mac's own app
(Word -> Microsoft Word, Command Prompt -> Terminal...), then every .app in the Applications folders, then whatever
`open -a` finds. Linux: the program on PATH. After starting it, `started()` checks the app really came up: its window
on Windows, "is it running" on a Mac.

Closing: every window of the app is asked to close (like clicking X, so unsaved work still gets its "save?" question;
on a Mac the app is asked to Quit, like Cmd+Q); apps that keep running in the system tray are reported, and only
stopped outright when force is asked for. Tony's own processes, his browser and the system's own are never stopped.
"""
from __future__ import annotations

import difflib
import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path

ALIASES = {   # everyday name -> what Windows starts
    "calculator": "calc", "calc": "calc", "notepad": "notepad", "paint": "mspaint", "word": "winword",
    "microsoft word": "winword", "excel": "excel", "microsoft excel": "excel", "powerpoint": "powerpnt",
    "outlook": "outlook", "file explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "command prompt": "cmd", "command line": "cmd", "cmd": "cmd", "terminal": "wt", "powershell": "powershell",
    "task manager": "taskmgr", "control panel": "control", "settings": "ms-settings:", "edge": "msedge",
    "microsoft edge": "msedge", "chrome": "chrome", "google chrome": "chrome", "firefox": "firefox",
    "camera": "microsoft.windows.camera:", "store": "ms-windows-store:", "microsoft store": "ms-windows-store:",
    "snipping tool": "snippingtool", "vs code": "code", "vscode": "code", "visual studio code": "code",
    "wordpad": "write", "registry editor": "regedit",
}
PROCESS_NAMES = {   # everyday name -> its program file (for closing)
    "word": ["winword.exe"], "excel": ["excel.exe"], "powerpoint": ["powerpnt.exe"], "outlook": ["outlook.exe"],
    "chrome": ["chrome.exe"], "google chrome": ["chrome.exe"], "edge": ["msedge.exe"], "firefox": ["firefox.exe"],
    "notepad": ["notepad.exe"], "paint": ["mspaint.exe"], "calculator": ["calculatorapp.exe", "calc.exe"],
    "spotify": ["spotify.exe"], "whatsapp": ["whatsapp.exe", "whatsapp.root.exe"], "telegram": ["telegram.exe"],
    "vlc": ["vlc.exe"], "zoom": ["zoom.exe"], "teams": ["ms-teams.exe", "teams.exe"], "vs code": ["code.exe"],
    "vscode": ["code.exe"], "file explorer": ["explorer.exe"], "explorer": ["explorer.exe"],
    "command prompt": ["cmd.exe"], "cmd": ["cmd.exe"], "command line": ["cmd.exe"], "powershell": ["powershell.exe"],
    "task manager": ["taskmgr.exe"], "settings": ["systemsettings.exe"], "ollama": ["ollama app.exe", "ollama.exe"],
}
NEVER_STOP = {"csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "smss.exe", "system",
              "explorer.exe", "dwm.exe", "svchost.exe", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe",
              "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "runtimebroker.exe"}
MAC_NEVER_STOP = {"finder", "dock", "windowserver", "loginwindow", "systemuiserver", "controlcenter", "launchd",
                  "kernel_task", "notificationcenter", "spotlight", "coreservicesuiagent"}
MAC_ALIASES = {   # everyday (often Windows) name -> the Mac app that does that job
    "word": "Microsoft Word", "microsoft word": "Microsoft Word", "excel": "Microsoft Excel",
    "microsoft excel": "Microsoft Excel", "powerpoint": "Microsoft PowerPoint", "outlook": "Microsoft Outlook",
    "teams": "Microsoft Teams", "edge": "Microsoft Edge", "microsoft edge": "Microsoft Edge",
    "chrome": "Google Chrome", "google chrome": "Google Chrome", "calculator": "Calculator", "calc": "Calculator",
    "notepad": "TextEdit", "wordpad": "TextEdit", "paint": "Preview", "command prompt": "Terminal",
    "command line": "Terminal", "cmd": "Terminal", "terminal": "Terminal", "powershell": "Terminal",
    "task manager": "Activity Monitor", "file explorer": "Finder", "explorer": "Finder", "files": "Finder",
    "settings": "System Settings", "control panel": "System Settings", "system preferences": "System Settings",
    "camera": "Photo Booth", "store": "App Store", "microsoft store": "App Store", "snipping tool": "Screenshot",
    "snip": "Screenshot", "vs code": "Visual Studio Code", "vscode": "Visual Studio Code",
    "media player": "QuickTime Player", "movies": "TV", "sticky notes": "Stickies", "clock": "Clock",
}
MAC_APP_DIRS = ["/Applications", "/Applications/Utilities", "~/Applications", "/System/Applications",
                "/System/Applications/Utilities", "/System/Library/CoreServices/Applications"]


COMMON = ["whatsapp", "spotify", "telegram", "zoom", "teams", "vlc", "skype", "discord", "netflix", "youtube music",
          "photos", "clock", "maps", "mail", "calendar", "obs", "steam", "capcut", "canva", "notion", "slack",
          "android studio", "ollama", "onenote", "access", "publisher", "acrobat", "adobe reader", "media player",
          "groove", "movies", "xbox", "snip", "sticky notes", "weather", "news", "copilot"]
APP_NAMES = sorted(set(ALIASES) | set(PROCESS_NAMES) | set(MAC_ALIASES) | set(COMMON), key=len, reverse=True)
APP_WORDS_RE = r"(" + "|".join(re.escape(n) for n in APP_NAMES) + r"|(\w+ )?(app|application|program))"


class AppError(RuntimeError):
    pass


class NotInstalled(AppError):
    """No app by that name is on the computer (so it may be worth offering to install it)."""

    def __init__(self, msg: str, closest: list[str] | None = None):
        super().__init__(msg)
        self.closest = closest or []


def _norm(s: str) -> str:
    s = re.sub(r"\b(the|my|app|application|program|please)\b", " ", (s or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+ ]", " ", s)).strip()


def best_match(query: str, names: list[str]) -> str | None:
    """The app name that best fits what the user said: exact, then starts-with, then contains, then close spelling."""
    q = _norm(query)
    if not q:
        return None
    normed = {n: _norm(n) for n in names}
    for test in (lambda n: n == q, lambda n: n.startswith(q + " ") or n.startswith(q),
                 lambda n: re.search(rf"\b{re.escape(q)}\b", n), lambda n: q in n):
        hits = [orig for orig, n in normed.items() if n and test(n)]
        if hits:
            return min(hits, key=len)                      # "Word" beats "WordPad" for "word"
    close = difflib.get_close_matches(q, list(normed.values()), n=1, cutoff=0.75)
    if close:
        return next(orig for orig, n in normed.items() if n == close[0])
    return None


# ---- the Start menu (Windows) --------------------------------------------------------------------------------------

_START: dict = {"at": 0.0, "apps": []}


def start_apps(runner=subprocess.run) -> list[dict]:
    """Every app in the Start menu: [{"Name", "AppID"}] (cached for 10 minutes)."""
    if time.time() - _START["at"] < 600 and _START["apps"]:
        return _START["apps"]
    try:
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
        r = runner(["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
                   capture_output=True, text=True, timeout=30, **kw)
        data = json.loads(r.stdout or "[]")
        apps = data if isinstance(data, list) else [data]
        apps = [a for a in apps if isinstance(a, dict) and a.get("Name") and a.get("AppID")]
    except Exception:
        apps = []
    _START.update(at=time.time(), apps=apps)
    return apps


def start_menu_shortcuts() -> dict[str, Path]:
    out: dict[str, Path] = {}
    for base in (os.environ.get("PROGRAMDATA", ""), os.environ.get("APPDATA", "")):
        d = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" if base else None
        if d and d.is_dir():
            for lnk in d.rglob("*.lnk"):
                if not re.search(r"uninstall|readme|help|website", lnk.stem, re.I):
                    out.setdefault(lnk.stem, lnk)
    return out


def open_app(name: str, runner=subprocess.run, popen=subprocess.Popen) -> str:
    """Start an app. -> the name it was found under. Raises AppError with plain words."""
    app = (name or "").strip()
    if not app:
        raise AppError("say which app to open, by its name")
    if len(app) > 80 or re.search(r"[;&|<>`$\"]", app):
        raise AppError(f"'{app[:40]}' is an invalid app name: give just the app's name")
    system = platform.system()
    if system == "Darwin":
        return _open_on_mac(app, runner)
    if system != "Windows":
        import shutil
        for c in (app, app.lower(), app.lower().replace(" ", "-"), app.lower().replace(" ", "")):
            exe = shutil.which(c)
            if exe:
                popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return app
        raise NotInstalled(f"couldn't find an app called '{app}'")
    alias = ALIASES.get(_norm(app))
    if alias:
        try:
            os.startfile(alias)                                # type: ignore[attr-defined]
            return app
        except OSError:
            pass                                               # not installed under that name: look it up
    apps = start_apps(runner)
    hit = best_match(app, [a["Name"] for a in apps])
    if hit:
        appid = next(a["AppID"] for a in apps if a["Name"] == hit)
        popen(["explorer.exe", f"shell:AppsFolder\\{appid}"])
        return hit
    links = start_menu_shortcuts()
    hit = best_match(app, list(links))
    if hit:
        os.startfile(str(links[hit]))                          # type: ignore[attr-defined]
        return hit
    try:
        os.startfile(app)                                      # type: ignore[attr-defined]
        return app
    except OSError:
        pass
    near = difflib.get_close_matches(_norm(app), [_norm(a["Name"]) for a in apps], n=3, cutoff=0.5)
    raise NotInstalled(f"there's no app called '{app}' on this computer" + (f" (closest: {', '.join(near)})" if near
                                                                            else ""), near)


# ---- the Mac --------------------------------------------------------------------------------------------------------

def mac_apps(dirs: list[str] | None = None) -> dict[str, str]:
    """Every app in the Mac's Applications folders: {"Microsoft Word": "/Applications/Microsoft Word.app"}."""
    out: dict[str, str] = {}
    for d in dirs or MAC_APP_DIRS:
        base = Path(os.path.expanduser(d))
        try:
            for item in sorted(base.iterdir()):
                if item.suffix == ".app":
                    out.setdefault(item.stem, str(item))
        except OSError:
            continue
    return out


def _open_on_mac(app: str, runner, dirs: list[str] | None = None) -> str:
    found = mac_apps(dirs)
    want = MAC_ALIASES.get(_norm(app))
    if want == "System Settings" and want not in found and "System Preferences" in found:
        want = "System Preferences"                          # macOS 12 and older
    hit = want if want in found else best_match(app, list(found))
    tries = ([(hit, found[hit])] if hit else []) + [(want or app, want or app)]
    for name, target in tries:
        r = runner(["open", "-a", target], capture_output=True, text=True, timeout=15)
        if not r.returncode:
            return name
    near = difflib.get_close_matches(_norm(app), [_norm(n) for n in found], n=3, cutoff=0.5)
    near = [next(n for n in found if _norm(n) == x) for x in near]
    raise NotInstalled(f"there's no app called '{app}' on this Mac" + (f" (closest: {', '.join(near)})" if near
                                                                       else ""), near)


def mac_running(app: str, runner=subprocess.run) -> bool | None:
    """Is that Mac app running? (asks the Mac itself; needs no special permission). None = couldn't ask."""
    name = app.replace("\\", "").replace('"', "")
    try:
        r = runner(["osascript", "-e", f'application "{name}" is running'], capture_output=True, text=True,
                   timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    return (r.stdout or "").strip().lower() == "true"


# ---- did it really start? -------------------------------------------------------------------------------------------

def windows_before() -> set | None:
    """The windows open right now (Windows), to tell the app's new window apart. None where that can't be seen."""
    if platform.system() != "Windows":
        return None
    from jarvis.integrations import screen_windows as sw
    try:
        return {w["hwnd"] for w in sw.list_windows()} if sw.supported() else None
    except Exception:
        return None


def started(found: str, asked: str, before: set | None, timeout: float = 10.0, runner=subprocess.run,
            sleep=time.sleep) -> tuple[str, str]:
    """Check the app really came up after opening it. -> (state, what to tell the user):
    "window" its window is on the screen; "running" it runs but no window showed (still loading, or a tray app);
    "missing" nothing of it can be seen; "unknown" this computer can't be checked."""
    system = platform.system()
    if system == "Darwin":
        end = time.monotonic() + timeout
        while True:
            up = mac_running(found, runner)
            if up is None:
                return "unknown", ""
            if up:
                return "running", f"{found} is running (it's in the Dock)."
            if time.monotonic() >= end:
                return "missing", (f"I asked the Mac to open {found}, but after {timeout:.0f} seconds it isn't "
                                   "running: it may have closed straight away or be stuck starting")
            sleep(0.5)
    if system != "Windows" or before is None:
        return "unknown", ""
    from jarvis.integrations import screen_windows as sw
    w = None
    for i, query in enumerate(dict.fromkeys([found, asked])):
        try:
            w = sw.wait_for_window(query, before, timeout=timeout if i == 0 else 0.5, sleep=sleep)
        except Exception:
            w = None
        if w is not None:
            break
    if w is not None:
        return "window", f"Its window is on the screen: {sw.describe(w)}."
    try:
        alive = app_processes(found) or app_processes(asked)
    except Exception:
        alive = []
    if alive:
        return "running", (f"{found} is running, but no window of it showed up in {timeout:.0f} seconds: it may "
                           "still be loading, or it runs in the system tray (bottom-right, by the clock)")
    return "missing", (f"I started {found}, but after {timeout:.0f} seconds there's no window and it isn't running: "
                       "it may have closed straight away, or be waiting behind another window")


# ---- closing ---------------------------------------------------------------------------------------------------------

def _tony_pids() -> set[int]:
    """Tony himself and the program that started him (closing those would switch him off)."""
    pids = {os.getpid()}
    try:
        import psutil
        p = psutil.Process()
        for parent in p.parents()[:3]:
            pids.add(parent.pid)
    except Exception:
        pids.add(os.getppid())
    return pids


def _is_tony_browser(proc) -> bool:
    try:
        cmd = " ".join(proc.cmdline())
    except Exception:
        return False
    return "--remote-debugging-port" in cmd or "edge-profile" in cmd or "browser-profile" in cmd


def app_processes(name: str, procs=None) -> list:
    """Running processes of the app the user named (never Tony's own or Windows' own)."""
    import psutil
    q = _norm(name)
    mac = platform.system() == "Darwin"
    wanted = {MAC_ALIASES[q]} if mac and q in MAC_ALIASES else set(PROCESS_NAMES.get(q, []))
    procs = list(procs if procs is not None else psutil.process_iter(["pid", "name"]))
    names = sorted({(p.info.get("name") or "") for p in procs if p.info.get("name")})
    if not wanted:
        stems = {n: n.lower().removesuffix(".exe") for n in names}
        hit = best_match(q, list(stems.values()))
        if hit:
            wanted = {n.lower() for n, s in stems.items() if s == hit}
    mine = _tony_pids()
    out = []
    for p in procs:
        n = (p.info.get("name") or "").lower()
        if n in {w.lower() for w in wanted} and p.info.get("pid") not in mine and n not in NEVER_STOP \
                and n not in MAC_NEVER_STOP \
                and not _is_tony_browser(p):
            out.append(p)
    return out


def mac_quit(app: str, runner=subprocess.run) -> bool:
    """Ask a Mac app to Quit (Cmd+Q). -> whether the Mac took the request."""
    name = app.replace("\\", "").replace('"', "")
    try:
        r = runner(["osascript", "-e", f'quit app "{name}"'], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def close_app(name: str, force: bool = False, wait: float = 6.0, sleep=time.sleep) -> dict:
    """Close an app: its windows first (politely), then, if force, any of it still running.
    -> {"windows": n closed, "stopped": n, "still_running": [names], "found": bool, "kept": note}"""
    import psutil

    from jarvis.integrations import screen_windows as sw
    q = _norm(name)
    explorer = q in ("file explorer", "explorer", "files")
    procs = app_processes(name)
    exes = {(p.info.get("name") or "").lower() for p in procs} or ({"explorer.exe"} if explorer else set())
    closed = 0
    if platform.system() == "Darwin":
        for app in sorted({p.info.get("name") or "" for p in procs} - {""}):
            if mac_quit(app):                              # like Cmd+Q: unsaved work still asks first
                closed += 1
    elif sw.supported():
        wins = [w for w in sw.list_windows() if (w.get("exe") or "").lower() in exes
                and w.get("class") not in sw.SHELL_CLASSES and not sw.is_tony(w)]
        if explorer:                                       # only its folder windows, never the desktop/taskbar
            wins = [w for w in wins if w.get("class") == "CabinetWClass"]
        for w in wins:
            try:
                sw.window_action(w, "close")
                closed += 1
            except Exception:
                pass
    if not procs and not closed:
        return {"found": False, "windows": 0, "stopped": 0, "still_running": []}
    end = time.time() + wait
    alive = procs
    while time.time() < end:
        alive = [p for p in procs if p.is_running()]
        if not alive:
            break
        sleep(0.5)
    stopped = 0
    if force and alive:
        for p in alive:
            try:
                p.terminate()
            except psutil.Error:
                pass
        gone, alive = psutil.wait_procs(alive, timeout=4)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
        stopped = len(gone) + len(alive)
        alive = [p for p in alive if p.is_running()]
    return {"found": True, "windows": closed, "stopped": stopped, "how": "quit" if platform.system() == "Darwin" else "x",
            "still_running": sorted({(p.info.get("name") or "?") for p in alive if p.is_running()})}
