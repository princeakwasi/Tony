"""Running commands (Command Prompt / PowerShell, also as administrator), power (lock, sleep, restart, shut down),
volume, brightness and keyboard input. Windows first; macOS/Linux where there's a simple equivalent (on a Mac commands
run in the user's own login shell, zsh, so Homebrew's programs are found; administrator = the Mac's password box)."""
from __future__ import annotations

import os
import platform
import re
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


def _ps(text: str) -> str:
    """A PowerShell single-quoted string (nothing inside is interpreted)."""
    return "'" + str(text).replace("'", "''") + "'"


def _encoded(script: str) -> str:
    import base64
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def shell_cmd(command: str, shell: str) -> list[str] | str:
    """How the command is started. On Windows, Command Prompt gets the command EXACTLY as typed: a string with
    cmd's own /s quoting, never a Python argument list (Python escapes quotes as \\", which cmd.exe doesn't
    understand, so every command with "quoted paths" broke). PowerShell gets it base64-encoded (-EncodedCommand), so
    no quoting can go wrong either, with UTF-8 output so names with accents survive."""
    if shell == "powershell":
        exe = "powershell" if WIN else ("pwsh" if __import__("shutil").which("pwsh") else "sh")
        if exe == "sh":
            return ["sh", "-c", command]
        # no progress bars: with the output captured, PowerShell writes them to the error stream as CLIXML
        # ("#< CLIXML ... Preparing modules for first use"), which read like an error or a result
        script = ("$ProgressPreference = 'SilentlyContinue'\n"
                  "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}\n" + command)
        return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
                _encoded(script)]
    if WIN:
        return f'cmd.exe /d /s /c "{command}"'
    if platform.system() == "Darwin" and Path("/bin/zsh").exists():
        return ["/bin/zsh", "-lc", command]             # login shell: the PATH the user's Terminal has (brew too)
    return ["sh", "-c", command]


def _applescript(text: str) -> str:
    """A double-quoted AppleScript string."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _mac_admin(command: str, shell: str, timeout: float, runner=None) -> tuple[int, str]:
    """macOS: the Mac shows its own password box (like Terminal's sudo, but a window); runs only after the
    password is typed there. Output comes straight back."""
    import shlex
    args = shell_cmd(command, shell)
    line = args if isinstance(args, str) else " ".join(shlex.quote(a) for a in args)
    script = (f"export PATH=/opt/homebrew/bin:/usr/local/bin:$PATH; cd {shlex.quote(str(Path.home()))} && "
              f"( {line} ) 2>&1")
    run = runner or subprocess.run
    try:
        p = run(["osascript", "-e", f"do shell script {_applescript(script)} with administrator privileges"],
                capture_output=True, text=True, timeout=timeout, errors="replace")
    except subprocess.TimeoutExpired:
        return 124, f"nobody typed the Mac's password within {timeout:.0f} seconds, so it didn't run"
    except OSError as e:
        return 127, f"couldn't ask the Mac for administrator rights: {e}"
    out, err = (p.stdout or "").strip(), (p.stderr or "").strip()
    if p.returncode == 0:
        return 0, out
    if "-128" in err or "User canceled" in err or "user canceled" in err.lower():
        return 1223, "the password box on the Mac was cancelled, so it didn't run"
    m = __import__("re").search(r"execution error: (.*?)(?: \((-?\d+)\))?$", err, __import__("re").S)
    msg = (m.group(1).strip() if m else err) or "no reason given"
    code = int(m.group(2)) if m and m.group(2) and m.group(2).lstrip("-").isdigit() else p.returncode
    return code or 1, msg


def _lines_as_script(command: str, shell: str, folder: Path) -> str:
    """Several lines for Command Prompt (cmd /c runs only the first) -> a batch file in `folder` that runs them all,
    and the command that calls it. One line, or PowerShell: unchanged."""
    lines = [l for l in (command or "").replace("\r\n", "\n").split("\n") if l.strip()]
    if not (WIN and shell != "powershell" and len(lines) > 1):
        return command
    bat = folder / "tony-commands.cmd"
    try:
        enc = "oem" if WIN else "utf-8"
        "".encode(enc)
    except LookupError:
        enc = "utf-8"
    bat.write_text("@echo off\r\n" + "\r\n".join(lines) + "\r\n", encoding=enc, errors="replace", newline="")
    return f'call "{bat}"'


def clixml_text(text: str) -> str:
    """PowerShell's error stream as plain text. With the output captured it arrives as '#< CLIXML <Objs ...>': the real
    errors are its <S S="Error"> parts; progress notes ('Preparing modules for first use.') aren't errors at all."""
    if not text or "#< CLIXML" not in text:
        return text
    import html
    head, _, rest = text.partition("#< CLIXML")
    parts = []
    for m in re.finditer(r'<S S="(?:Error|Warning)">(.*?)</S>', rest, re.S):
        piece = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda x: chr(int(x.group(1), 16)), m.group(1))
        parts.append(html.unescape(piece))
    tail = re.sub(r"<Objs.*?</Objs>", "", rest, flags=re.S).strip()
    return "\n".join(x for x in (head.strip(), "".join(parts).strip(), tail) if x).strip()


def _decode(data: bytes, shell: str) -> str:
    if not data:
        return ""
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16", "replace")
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", "replace")
    if WIN and shell != "powershell":
        try:
            return data.decode("oem", "replace")              # what Command Prompt writes (code page 437/850)
        except LookupError:
            pass
    return data.decode("utf-8", "replace")


def _kill_tree(p) -> None:
    """Stop the command AND everything it started (killing cmd.exe alone leaves its programs running)."""
    try:
        if WIN:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=15,
                           creationflags=0x08000000)
        else:
            import signal
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        p.kill()
    except Exception:
        pass


def run_command(command: str, shell: str = "cmd", timeout: float = 120, cwd: str | None = None,
                runner=None) -> tuple[int, str]:
    """Run and capture the output. 124 = still running at the timeout (then it and what it started are stopped).
    Output goes to temporary files, not pipes: a program the command starts (start notepad, a server) keeps a pipe
    open and made Tony wait until it closed, sometimes forever; a file never blocks. Nothing waits for typing: a
    Yes/No prompt gets 'no input' at once instead of hanging until the timeout."""
    import shutil
    scratch = Path(tempfile.mkdtemp(prefix="tony-cmd-"))
    try:
        return _run(_lines_as_script(command, shell, scratch), shell, timeout, cwd, runner)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _run(command: str, shell: str, timeout: float, cwd: str | None, runner) -> tuple[int, str]:
    args = shell_cmd(command, shell)
    where = cwd or str(Path.home())
    if runner is not None:                               # tests bring a subprocess.run of their own
        p = runner(args, capture_output=True, text=True, timeout=timeout, cwd=where, errors="replace")
        errors = clixml_text(p.stderr or "").strip()
        return p.returncode, ((p.stdout or "") + (f"\n[errors]\n{errors}" if errors else "")).strip()
    kw = {"creationflags": 0x08000000} if WIN else {"start_new_session": True}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=err, cwd=where, **kw)
        except OSError as e:
            return 127, f"couldn't start {shell}: {e}"
        late = False
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            late = True
            _kill_tree(p)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        out.seek(0)
        err.seek(0)
        text, errors = _decode(out.read(), shell).strip(), clixml_text(_decode(err.read(), shell)).strip()
    if late:
        return 124, (text + (f"\n{errors}" if errors else "") + f"\n(still running after {timeout:.0f} seconds, so I "
                     "stopped it. For a long job, run it again with a longer timeout (up to 30 minutes), or visible "
                     "in a window.)").strip()
    return p.returncode, (text + (f"\n[errors]\n{errors}" if errors else "")).strip()


def run_as_admin(command: str, shell: str = "powershell", timeout: float = 300, runner=None) -> tuple[int, str]:
    """Run elevated. Windows shows 'allow this app to make changes?' ON THE LAPTOP; it runs only after someone clicks
    Yes. It runs in the home folder (like every other command) and its output is collected through a file. Every
    path is quoted: a user name with a space in it (C:\\Users\\Akwasi Boateng) broke every elevated command."""
    if not WIN:
        if is_admin():
            return run_command(command, shell, timeout, runner=runner)
        if platform.system() == "Darwin":
            return _mac_admin(command, shell, timeout, runner)
        return 1, ("running as administrator from here only works on Windows and Mac; on Linux run it with sudo "
                   "in a visible terminal (visible=true)")
    if is_admin():
        return run_command(command, shell, timeout, runner=runner)
    import shutil
    tmp = Path(tempfile.mkdtemp(prefix="tony-admin-"))
    out_f, home = tmp / "out.txt", str(Path.home())
    try:
        command = _lines_as_script(command, shell, tmp)
        if shell == "powershell":
            script = tmp / "run.ps1"
            script.write_text(f"Set-Location -LiteralPath {_ps(home)}\n& {{ {command} }} *> {_ps(out_f)}\n"
                              "exit $LASTEXITCODE\n", encoding="utf-8-sig")
            exe, args = "powershell", f'-NoProfile -ExecutionPolicy Bypass -File "{script}"'
        else:
            exe, args = "cmd.exe", f'/d /s /c "cd /d "{home}" && ({command}) > "{out_f}" 2>&1"'
        launcher = (f"$p = Start-Process {exe} -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList "
                    f"{_ps(args)}; exit $p.ExitCode")
        code, msg = run_command(launcher, "powershell", timeout, runner=runner)
        try:
            out = _decode(out_f.read_bytes(), shell) if out_f.is_file() else None
        except OSError:
            out = None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if "canceled" in msg.lower() or "cancelled" in msg.lower():
        return 1223, ("Windows asked 'allow this app to make changes?' on the laptop and it wasn't allowed (or nobody "
                      "was there to click Yes). No program can click it: someone at the laptop has to.")
    if out is None:
        return code or 1, f"it didn't run as administrator: {msg or 'Windows gave no reason'}"
    return code, (out or msg).strip()


def open_visible(command: str, shell: str = "cmd") -> None:
    """Run it in a window the user can see, which stays open."""
    if WIN:
        if shell != "powershell":                        # several lines: a batch file (kept: the window still uses it)
            command = _lines_as_script(command, shell, Path(tempfile.mkdtemp(prefix="tony-cmd-")))
        args = (["powershell", "-NoExit", "-ExecutionPolicy", "Bypass", "-EncodedCommand", _encoded(command)]
                if shell == "powershell" else f'cmd.exe /s /k "{command}"')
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
