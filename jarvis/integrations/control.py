"""Running commands (Command Prompt / PowerShell, also as administrator), power (lock, sleep, restart, shut down),
volume, brightness and keyboard input. Windows first; macOS/Linux where there's a simple equivalent."""
from __future__ import annotations

import os
import platform
import subprocess
import tempfile
import time
from pathlib import Path

WIN = os.name == "nt"
MAX_OUT = 8000


def is_admin() -> bool:
    if not WIN:
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def shell_cmd(command: str, shell: str) -> list[str]:
    if shell == "powershell":
        exe = "powershell" if WIN else ("pwsh" if __import__("shutil").which("pwsh") else "sh")
        if exe == "sh":
            return ["sh", "-c", command]
        return [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command]
    if WIN:
        return ["cmd.exe", "/d", "/c", command]
    return ["sh", "-c", command]


def run_command(command: str, shell: str = "cmd", timeout: float = 120, cwd: str | None = None,
                runner=subprocess.run) -> tuple[int, str]:
    """Run and capture the output. 124 = still running at the timeout."""
    kw = {"creationflags": 0x08000000} if WIN else {}
    try:
        p = runner(shell_cmd(command, shell), capture_output=True, text=True, timeout=timeout, cwd=cwd or str(Path.home()),
                   errors="replace", **kw)
        return p.returncode, ((p.stdout or "") + (f"\n[errors]\n{p.stderr}" if p.stderr else "")).strip()
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return 124, (out + f"\n(still running after {timeout:.0f} seconds, so I stopped waiting)").strip()
    except OSError as e:
        return 127, f"couldn't start {shell}: {e}"


def run_as_admin(command: str, shell: str = "powershell", timeout: float = 300, runner=subprocess.run) -> tuple[int, str]:
    """Run elevated. Windows shows 'allow this app to make changes?' ON THE LAPTOP; it runs only after someone clicks
    Yes. The output is collected through a file."""
    if not WIN:
        return 1, "running as administrator from here only works on Windows"
    if is_admin():
        return run_command(command, shell, timeout, runner=runner)
    tmp = Path(tempfile.mkdtemp(prefix="tony-admin-"))
    out_f, script = tmp / "out.txt", tmp / "run.ps1"
    inner = command if shell == "powershell" else f"cmd.exe /d /c {command}"
    script.write_text(f"& {{ {inner} }} *> '{out_f}'\nexit $LASTEXITCODE\n", encoding="utf-8-sig")
    launcher = (f"$p = Start-Process powershell -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList "
                f"'-NoProfile','-ExecutionPolicy','Bypass','-File','{script}'; exit $p.ExitCode")
    code, msg = run_command(launcher, "powershell", timeout, runner=runner)
    try:
        out = out_f.read_text(encoding="utf-8", errors="replace") if out_f.is_file() else ""
    except OSError:
        out = ""
    if not out_f.is_file() and (code != 0 or "canceled" in msg.lower() or "cancelled" in msg.lower()):
        return 1223, ("Windows asked 'allow this app to make changes?' on the laptop and it wasn't allowed (or nobody "
                      "was there to click Yes). No program can click it: someone at the laptop has to.")
    return code, (out or msg).strip()


def open_visible(command: str, shell: str = "cmd") -> None:
    """Run it in a window the user can see, which stays open."""
    if WIN:
        args = (["powershell", "-NoExit", "-ExecutionPolicy", "Bypass", "-Command", command] if shell == "powershell"
                else ["cmd.exe", "/k", command])
        subprocess.Popen(args, cwd=str(Path.home()), creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        from jarvis.integrations.opener import open_terminal
        open_terminal(command)


# ---- power ----------------------------------------------------------------------------------------------------------

def power(action: str, delay: int = 60, runner=subprocess.run) -> str:
    system = platform.system()
    delay = max(0, min(int(delay), 3600))
    if system == "Windows":
        cmds = {"lock": ["rundll32.exe", "user32.dll,LockWorkStation"],
                "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                "restart": ["shutdown", "/r", "/t", str(delay), "/c", "Tony is restarting the computer"],
                "shutdown": ["shutdown", "/s", "/t", str(delay), "/c", "Tony is shutting the computer down"],
                "cancel": ["shutdown", "/a"],
                "sign_out": ["shutdown", "/l"]}
    elif system == "Darwin":
        cmds = {"lock": ["pmset", "displaysleepnow"], "sleep": ["pmset", "sleepnow"],
                "restart": ["osascript", "-e", 'tell app "System Events" to restart'],
                "shutdown": ["osascript", "-e", 'tell app "System Events" to shut down'],
                "cancel": ["true"], "sign_out": ["osascript", "-e", 'tell app "System Events" to log out']}
    else:
        cmds = {"lock": ["loginctl", "lock-session"], "sleep": ["systemctl", "suspend"],
                "restart": ["shutdown", "-r", f"+{max(1, delay // 60)}"],
                "shutdown": ["shutdown", "-h", f"+{max(1, delay // 60)}"], "cancel": ["shutdown", "-c"],
                "sign_out": ["loginctl", "terminate-user", os.environ.get("USER", "")]}
    if action not in cmds:
        raise ValueError(f"unknown power action '{action}'")
    r = runner(cmds[action], capture_output=True, text=True, timeout=30)
    if r.returncode not in (0, None) and action != "cancel":
        raise RuntimeError((r.stderr or r.stdout or "it failed").strip()[:300])
    return action


# ---- volume / brightness / keys (Windows) --------------------------------------------------------------------------

VK = {"backspace": 0x08, "tab": 0x09, "enter": 0x0D, "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
      "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21, "pagedown": 0x22,
      "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C,
      "insert": 0x2D, "delete": 0x2E, "del": 0x2E, "win": 0x5B, "windows": 0x5B, "volumemute": 0xAD,
      "volumedown": 0xAE, "volumeup": 0xAF, "nexttrack": 0xB0, "prevtrack": 0xB1, "playpause": 0xB3,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}


def _keybd(vk: int, up: bool = False) -> None:
    import ctypes
    ctypes.windll.user32.keybd_event(vk, 0, 2 if up else 0, 0)


def press(combo: str, sleep=time.sleep) -> None:
    """'ctrl+s', 'alt+f4', 'win+d', 'enter', 'ctrl+shift+esc'."""
    if not WIN:
        raise RuntimeError("pressing keys from here only works on Windows")
    keys = []
    for part in combo.lower().replace(" ", "").split("+"):
        if part in VK:
            keys.append(VK[part])
        elif len(part) == 1 and part.isalnum():
            keys.append(ord(part.upper()))
        else:
            raise ValueError(f"unknown key '{part}'")
    for k in keys:
        _keybd(k)
        sleep(0.03)
    for k in reversed(keys):
        _keybd(k, up=True)
        sleep(0.03)


def type_text(text: str, sleep=time.sleep) -> None:
    """Type text into whatever window is in front (any language: Unicode key events)."""
    if not WIN:
        raise RuntimeError("typing from here only works on Windows")
    import ctypes
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    send = ctypes.windll.user32.SendInput
    for ch in text:
        if ch == "\n":
            press("enter", sleep)
            continue
        for flags in (0x0004, 0x0004 | 0x0002):                 # KEYEVENTF_UNICODE, then key up
            inp = INPUT(type=1)
            inp.ki = KEYBDINPUT(0, ord(ch), flags, 0, 0)
            send(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        sleep(0.008)


def volume(action: str, level: int | None = None, sleep=time.sleep) -> str:
    """up / down / mute (toggle) / set to a level (0-100, in 2% steps)."""
    if not WIN:
        raise RuntimeError("changing the volume from here only works on Windows")
    if action == "mute":
        press("volumemute", sleep)
        return "toggled mute"
    if action in ("up", "down"):
        for _ in range(5):                                         # ~10%
            press(f"volume{action}", sleep)
        return f"turned the volume {action}"
    if action == "set" and level is not None:
        lvl = max(0, min(int(level), 100))
        for _ in range(50):
            press("volumedown", sleep)
        for _ in range(round(lvl / 2)):
            press("volumeup", sleep)
        return f"set the volume to about {lvl}%"
    raise ValueError("volume action must be up, down, mute or set (with a level)")


def brightness(level: int, runner=subprocess.run) -> str:
    """Laptop screens only (external monitors don't take this)."""
    if not WIN:
        raise RuntimeError("changing brightness from here only works on Windows")
    lvl = max(0, min(int(level), 100))
    code, out = run_command(f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
                            f".WmiSetBrightness(1,{lvl})", "powershell", 30, runner=runner)
    if code != 0:
        raise RuntimeError("this screen doesn't let programs change its brightness (external monitors usually don't)")
    return f"set the brightness to {lvl}%"


# ---- mouse ----------------------------------------------------------------------------------------------------------

def click(x: int, y: int, button: str = "left", double: bool = False, sleep=time.sleep) -> None:
    """Move the mouse to (x, y) on the screen (real pixels, any monitor) and click."""
    if not WIN:
        raise RuntimeError("clicking on the screen from here only works on Windows")
    import ctypes
    u = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)          # same real-pixel coordinates as the screenshots
    except Exception:
        pass
    u.SetCursorPos(int(x), int(y))
    sleep(0.08)
    down, up = (0x0008, 0x0010) if button == "right" else (0x0002, 0x0004)
    for _ in range(2 if double else 1):
        u.mouse_event(down, 0, 0, 0, 0)
        sleep(0.04)
        u.mouse_event(up, 0, 0, 0, 0)
        sleep(0.08)


def scroll(amount: int, x: int | None = None, y: int | None = None) -> None:
    """Scroll the mouse wheel (positive = up) over (x, y) if given."""
    if not WIN:
        raise RuntimeError("scrolling from here only works on Windows")
    import ctypes
    u = ctypes.windll.user32
    if x is not None and y is not None:
        u.SetCursorPos(int(x), int(y))
    u.mouse_event(0x0800, 0, 0, int(amount) * 120, 0)
