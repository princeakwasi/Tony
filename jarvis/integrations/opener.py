"""Open something on the computer so it can be seen: a folder (File Explorer), the command line (optionally running
a command in it), a file, or an app. Used by send_screenshot's `open` and by open_folder."""
from __future__ import annotations

import os
import platform
import re
import shlex
import subprocess
import webbrowser
from pathlib import Path

TERMINAL = re.compile(r"^\s*(cmd|cmd\.exe|command( line| prompt)?|terminal|console|powershell|shell|cli)\s*$", re.I)
KNOWN_FOLDERS = {"downloads": "Downloads", "documents": "Documents", "desktop": "Desktop", "pictures": "Pictures",
                 "photos": "Pictures", "music": "Music", "videos": "Videos", "home": "", "my files": ""}
WINDOW_TITLE = "Tony command line"


class OpenError(RuntimeError):
    pass


def folder_path(name: str) -> Path | None:
    """'Downloads', 'my documents folder', 'C:\\\\TonyApps', '~/Music/Sarkodie' -> an existing folder, or None."""
    n = (name or "").strip().strip('"').strip("'")
    low = re.sub(r"\b(my|the|folder|directory)\b", "", n.lower()).strip()
    if low in KNOWN_FOLDERS:
        sub = KNOWN_FOLDERS[low]
        if low in ("documents", "desktop"):
            try:
                from jarvis.skills.blog import desktop_dir, documents_dir
                return (documents_dir() if low == "documents" else desktop_dir()).resolve()
            except Exception:
                pass
        p = Path.home() / sub if sub else Path.home()
        return p if p.is_dir() else None
    p = Path(n).expanduser()
    if not p.is_absolute():
        p = Path.home() / n
    return p.resolve() if p.is_dir() else None


def open_folder(path: Path) -> str:
    """Show the folder in File Explorer / Finder. -> words to find its window by."""
    system = platform.system()
    if system == "Windows":
        subprocess.Popen(["explorer.exe", str(path)])
    elif system == "Darwin":
        subprocess.run(["open", str(path)], check=False, timeout=15)
    else:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"{path.name or str(path)} explorer"


def open_terminal(command: str = "", folder: Path | None = None) -> str:
    """A new command-line window (titled so it's found again), running `command` and staying open."""
    system = platform.system()
    cwd = str(folder) if folder else str(Path.home())
    if system == "Windows":
        inner = f"title {WINDOW_TITLE}" + (f" && {command}" if command else "")
        subprocess.Popen(f'cmd.exe /s /k "{inner}"', cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE)
    elif system == "Darwin":
        script = f"cd {shlex.quote(cwd)}" + (f"; {command}" if command else "")
        subprocess.run(["osascript", "-e", f'tell application "Terminal" to do script {json_str(script)}',
                        "-e", 'tell application "Terminal" to activate'], check=False, timeout=15)
    else:
        for term in (["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["xterm", "-e"]):
            try:
                subprocess.Popen(term + ["sh", "-c", (command + "; exec sh") if command else "sh"], cwd=cwd)
                break
            except OSError:
                continue
        else:
            raise OpenError("no terminal program found on this computer")
    return f"{WINDOW_TITLE} terminal"


def json_str(s: str) -> str:
    """A double-quoted AppleScript string."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'   # accents stay as they are


def open_file(path: Path) -> str:
    system = platform.system()
    if system == "Windows":
        os.startfile(str(path))                                   # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.run(["open", str(path)], check=False, timeout=15)
    else:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path.stem


def open_thing(what: str, command: str = "", check_path=None) -> dict:
    """Open whatever `what` names. -> {"kind": "terminal"|"folder"|"file"|"app"|"url", "find": words for its window,
    "label": what to call it}. `check_path` (path -> path) applies the file tools' safety rules to folders/files."""
    w = (what or "").strip()
    if not w:
        raise OpenError("say what to open: a folder, 'command line', a file or an app")
    if TERMINAL.match(w):
        return {"kind": "terminal", "find": open_terminal(command), "label": "the command line"
                + (f" (running: {command})" if command else "")}
    if re.match(r"^(https?://|www\.)", w, re.I):
        webbrowser.open(w if w.lower().startswith("http") else "https://" + w)
        return {"kind": "url", "find": "edge chrome firefox", "label": w}
    folder = folder_path(w)
    if folder is not None:
        if check_path:
            folder = check_path(str(folder))
        return {"kind": "folder", "find": open_folder(folder), "label": f"the folder {folder}", "path": str(folder)}
    p = Path(w).expanduser()
    if p.is_file() or (not p.is_absolute() and (Path.home() / w).is_file()):
        f = p if p.is_file() else Path.home() / w
        if check_path:
            f = check_path(str(f))
        return {"kind": "file", "find": open_file(Path(f)), "label": f"the file {f}", "path": str(f)}
    if re.search(r"[\\\\/:]", w):
        raise OpenError(f"there's no folder or file at '{w}'")
    from jarvis.skills.system import OpenApp
    from jarvis.skills.base import SkillContext, SkillError
    try:
        OpenApp(SkillContext(config={})).run(app=w)
    except SkillError as e:
        raise OpenError(str(e)) from e
    return {"kind": "app", "find": w, "label": w}
