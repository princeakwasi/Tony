"""Tony starts by himself when you turn on the computer and sign in to Windows.

A 'Tony' shortcut in the user's Startup folder runs `setup.bat /autostart`: minimised, no browser tab (the Tony icon
opens his page), no questions, and a short wait for the internet. It's Windows' own "Startup apps" mechanism: no
administrator rights, and it shows in Task Manager > Startup apps, where it can also be switched off.

At sign-in, not before: Tony works on your desktop (screen, browser, microphone), which only exists once you're signed
in, so a Windows service would be the wrong tool.

The setting startup.with_windows (on by default) decides: every dashboard start makes the shortcut match it (creating
it, re-pointing it after Tony moves folders, removing it when switched off). A switch-off made in Task Manager is
Windows' own record and is left alone, except when the user asks Tony to start automatically."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

NAME = "Tony.lnk"
ARGS = "/autostart"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
SWITCHED_ON = bytes([2] + [0] * 11)        # Task Manager's record for an enabled startup item (03... = disabled)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
PS_READ = ("$l=$env:TONY_LNK; if(Test-Path -LiteralPath $l){$s=(New-Object -ComObject WScript.Shell)"
           ".CreateShortcut($l); $s.TargetPath; $s.Arguments}")
PS_WRITE = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:TONY_LNK); $s.TargetPath=$env:TONY_BAT; "
            "$s.Arguments=$env:TONY_ARGS; $s.WorkingDirectory=$env:TONY_DIR; $s.WindowStyle=7; "
            "$s.Description='Start Tony when you sign in'; $s.Save()")


def supported() -> bool:
    return os.name == "nt"


def startup_dir() -> Path:
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x07, None, 0, buf) == 0 and buf.value:   # CSIDL_STARTUP
                return Path(buf.value)
        except Exception:
            pass
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut() -> Path:
    return startup_dir() / NAME


def launcher(root: Path | None = None) -> Path:
    from jarvis import selfguard
    return (root or selfguard.install_root()) / "setup.bat"


def _ps(script: str, env: dict, run=subprocess.run) -> tuple[int, str]:
    kw = {"creationflags": NO_WINDOW} if NO_WINDOW else {}
    try:
        p = run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60,
                env=dict(os.environ, **env), **kw)
        return p.returncode, (p.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def target(run=subprocess.run) -> str:
    """What the Startup shortcut runs ('' when there's none)."""
    if not shortcut().exists():
        return ""
    _, out = _ps(PS_READ, {"TONY_LNK": str(shortcut())}, run)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[0] if lines else ""


def switched_off_in_windows() -> bool:
    """Task Manager > Startup apps has 'Tony' disabled (the shortcut is there, but Windows won't run it)."""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED) as k:
            data, _ = winreg.QueryValueEx(k, NAME)
        return bool(data) and data[0] % 2 == 1                        # 02 = on, 03 = off
    except OSError:
        return False


def switch_on_in_windows() -> None:
    if os.name != "nt":
        return
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APPROVED) as k:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_BINARY, SWITCHED_ON)
    except OSError:
        pass


def status(root: Path | None = None, run=subprocess.run) -> dict:
    there = shortcut().exists()
    now = target(run) if there else ""
    return {"supported": supported(), "on": there, "target": now,
            "current": bool(now) and Path(now) == launcher(root), "blocked": there and switched_off_in_windows()}


def enable(root: Path | None = None, run=subprocess.run) -> bool:
    folder = launcher(root).parent
    try:
        startup_dir().mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    code, _ = _ps(PS_WRITE, {"TONY_LNK": str(shortcut()), "TONY_BAT": str(launcher(root)), "TONY_ARGS": ARGS,
                             "TONY_DIR": str(folder)}, run)
    return code == 0 and shortcut().exists()


def disable() -> bool:
    try:
        shortcut().unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def wanted(cfg: dict) -> bool:
    return bool(((cfg or {}).get("startup") or {}).get("with_windows", True))


def sync(cfg: dict, root: Path | None = None, run=subprocess.run) -> str:
    """Make the Startup shortcut match the setting. -> 'created' | 'repointed' | 'removed' | ''."""
    if not supported():
        return ""
    if not wanted(cfg):
        return "removed" if shortcut().exists() and disable() else ""
    st = status(root, run)
    if st["on"] and st["current"]:
        return ""
    if not launcher(root).is_file():                                   # not a normal install: leave Windows alone
        return ""
    return ("repointed" if st["on"] else "created") if enable(root, run) else ""
