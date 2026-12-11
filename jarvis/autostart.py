"""Tony starts by himself when you turn on the computer and sign in (Windows, and macOS).

A 'Tony' shortcut in the user's Startup folder runs `setup.bat /autostart`: minimised, no browser tab (the Tony icon
opens his page), no questions, and a short wait for the internet. It's Windows' own "Startup apps" mechanism: no
administrator rights, and it shows in Task Manager > Startup apps, where it can also be switched off.

At sign-in, not before: Tony works on your desktop (screen, browser, microphone), which only exists once you're signed
in, so a Windows service would be the wrong tool.

The setting startup.with_windows (on by default) decides: every dashboard start makes the shortcut match it (creating
it, re-pointing it after Tony moves folders, removing it when switched off). A switch-off made in Task Manager is
Windows' own record and is left alone, except when the user asks Tony to start automatically.

macOS: the same job is a LaunchAgent (~/Library/LaunchAgents/com.tony.assistant.plist) that runs `setup.command
--autostart` at login, the Mac's own per-user mechanism (no password; shows in System Settings > General > Login
Items). A switch-off recorded by `launchctl disable` is read and undone the same way as Task Manager's."""
from __future__ import annotations

import os
import platform
import plistlib
import subprocess
from pathlib import Path

NAME = "Tony.lnk"
ARGS = "/autostart"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
SWITCHED_ON = bytes([2] + [0] * 11)        # Task Manager's record for an enabled startup item (03... = disabled)
LABEL = "com.tony.assistant"               # the Mac's LaunchAgent
MAC_ARGS = "--autostart"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
PS_READ = ("$l=$env:TONY_LNK; if(Test-Path -LiteralPath $l){$s=(New-Object -ComObject WScript.Shell)"
           ".CreateShortcut($l); $s.TargetPath; $s.Arguments}")
PS_WRITE = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:TONY_LNK); $s.TargetPath=$env:TONY_BAT; "
            "$s.Arguments=$env:TONY_ARGS; $s.WorkingDirectory=$env:TONY_DIR; $s.WindowStyle=7; "
            "$s.Description='Start Tony when you sign in'; $s.Save()")


def mac() -> bool:
    return platform.system() == "Darwin"


def supported() -> bool:
    return os.name == "nt" or mac()


def startup_dir() -> Path:
    if mac():
        return Path.home() / "Library" / "LaunchAgents"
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
    return startup_dir() / (f"{LABEL}.plist" if mac() else NAME)


def launcher(root: Path | None = None) -> Path:
    from jarvis import selfguard
    return (root or selfguard.install_root()) / ("setup.command" if mac() else "setup.bat")


def agent(root: Path | None = None) -> dict:
    """The Mac's LaunchAgent: run the launcher at login, with Homebrew's programs on the PATH, logging to ~/.jarvis."""
    bat = launcher(root)
    logs = Path.home() / ".jarvis" / "logs"
    path = os.environ.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin"
    extra = [d for d in ("/opt/homebrew/bin", "/usr/local/bin") if d not in path.split(":")]
    return {"Label": LABEL, "ProgramArguments": ["/bin/bash", str(bat), MAC_ARGS], "RunAtLoad": True,
            "WorkingDirectory": str(bat.parent), "ProcessType": "Interactive",
            "EnvironmentVariables": {"PATH": ":".join([path] + extra), "TONY_AUTOSTART": "1"},
            "StandardOutPath": str(logs / "autostart.log"), "StandardErrorPath": str(logs / "autostart.log")}


def _launchctl(args: list[str], run=None) -> tuple[int, str]:
    try:
        p = (run or subprocess.run)(["launchctl", *args], capture_output=True, text=True, timeout=30)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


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
    if mac():
        try:
            args = plistlib.loads(shortcut().read_bytes()).get("ProgramArguments") or []
        except Exception:
            return ""
        return next((a for a in args if a.endswith((".command", ".sh"))), args[-1] if args else "")
    _, out = _ps(PS_READ, {"TONY_LNK": str(shortcut())}, run)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[0] if lines else ""


def switched_off_in_windows() -> bool:
    """Task Manager > Startup apps has 'Tony' disabled (the shortcut is there, but Windows won't run it).
    On a Mac: launchctl has Tony's LaunchAgent recorded as disabled."""
    if mac():
        import re
        code, out = _launchctl(["print-disabled", f"gui/{os.getuid()}"])
        return code == 0 and bool(re.search(rf'"{re.escape(LABEL)}"\s*=>\s*(disabled|true)', out))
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
    if mac():
        _launchctl(["enable", f"gui/{os.getuid()}/{LABEL}"])
        return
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
    if mac():                     # takes effect at the next login (loading it now would start a second Tony)
        try:
            (Path.home() / ".jarvis" / "logs").mkdir(parents=True, exist_ok=True)
            tmp = shortcut().with_suffix(".plist.part")
            tmp.write_bytes(plistlib.dumps(agent(root)))
            os.replace(tmp, shortcut())
            return True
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
