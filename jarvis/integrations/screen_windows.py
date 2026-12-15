"""Screenshots of ONE window ("just the terminal", "the Chrome window"), not the whole screen.

Matching is plain Python (tested anywhere). Capturing is Windows-only (ctypes):
  1. PrintWindow(PW_RENDERFULLCONTENT): the window draws itself into an image, even if other windows cover it, and
     nothing on the user's screen moves;
  2. if that comes back blank: bring the window to the front and grab its rectangle from the screen.
A minimised window is restored for the capture and minimised again afterwards.
"""
from __future__ import annotations

import io
import re
import sys
import time

TERMINAL_WORDS = {"terminal", "cmd", "command", "prompt", "console", "powershell", "shell", "cli", "bash", "wsl"}
TERMINAL_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow"}
TERMINAL_EXES = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "openconsole.exe",
                 "wt.exe", "bash.exe", "wsl.exe"}
APP_WORDS = {  # what people call an app -> its program file
    "chrome": "chrome.exe", "google": "chrome.exe", "edge": "msedge.exe", "firefox": "firefox.exe",
    "explorer": "explorer.exe", "folder": "explorer.exe", "files": "explorer.exe", "word": "winword.exe",
    "excel": "excel.exe", "powerpoint": "powerpnt.exe", "notepad": "notepad.exe", "vscode": "code.exe",
    "code": "code.exe", "whatsapp": "whatsapp.exe", "telegram": "telegram.exe", "spotify": "spotify.exe",
    "vlc": "vlc.exe", "outlook": "outlook.exe", "teams": "ms-teams.exe", "zoom": "zoom.exe", "settings":
    "systemsettings.exe", "calculator": "calculatorapp.exe", "paint": "mspaint.exe", "ollama": "ollama app.exe"}
STOP = {"the", "my", "of", "a", "an", "window", "screen", "shot", "screenshot", "current", "which", "is", "only",
        "send", "me", "that", "this", "app", "one", "just", "show", "it", "and", "to", "for", "on", "open", "opened",
        "running", "where", "picture", "photo", "image", "please", "sir", "in", "with", "now"}


def _words(q: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9.+#-]+", (q or "").lower()) if w not in STOP and len(w) >= 2]


def is_terminal(w: dict) -> bool:
    return w.get("class") in TERMINAL_CLASSES or (w.get("exe") or "").lower() in TERMINAL_EXES


def score(query: str, w: dict) -> int:
    """How well a window matches what the user called it. 0 = not it."""
    words = _words(query)
    title, exe = (w.get("title") or "").lower(), (w.get("exe") or "").lower()
    s = 0
    if any(x in TERMINAL_WORDS for x in words) and is_terminal(w):
        s += 5
    for x in words:
        if APP_WORDS.get(x) and APP_WORDS[x] == exe:
            s += 5
        if len(x) >= 3 and x in title:
            s += 2
        if len(x) >= 3 and x in exe.removesuffix(".exe"):
            s += 2
    return s


def match_window(query: str, windows: list[dict]) -> tuple[dict | None, list[dict]]:
    """-> (best window or None, all windows that matched at all, best first). Ties go to the window on top
    (`windows` is in on-screen order, front first)."""
    scored = [(score(query, w), -i, w) for i, w in enumerate(windows)]
    hits = [w for s, _, w in sorted(scored, key=lambda t: (t[0], t[1]), reverse=True) if s > 0]
    return (hits[0] if hits else None), hits


def describe(w: dict) -> str:
    exe = (w.get("exe") or "").removesuffix(".exe")
    return f"“{w.get('title', '')[:80]}”" + (f" ({exe})" if exe else "")


# ---- Windows: listing and capturing ----------------------------------------------------------------------------

def supported() -> bool:
    return sys.platform == "win32"


_API = None


def _api():
    """Private copies of user32/gdi32/dwmapi with every function's types declared: on 64-bit Windows, handles passed
    without declared types can be cut short and calls fail at random."""
    global _API
    if _API is not None:
        return _API
    import ctypes
    from ctypes import wintypes as W
    u, g, d = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32"), ctypes.WinDLL("dwmapi")

    def sig(fn, res, *args):
        fn.restype, fn.argtypes = res, list(args)
    sig(u.IsWindowVisible, W.BOOL, W.HWND)
    sig(u.GetWindowTextLengthW, ctypes.c_int, W.HWND)
    sig(u.GetWindowTextW, ctypes.c_int, W.HWND, W.LPWSTR, ctypes.c_int)
    sig(u.GetClassNameW, ctypes.c_int, W.HWND, W.LPWSTR, ctypes.c_int)
    sig(u.GetWindowThreadProcessId, W.DWORD, W.HWND, ctypes.POINTER(W.DWORD))
    sig(u.IsIconic, W.BOOL, W.HWND)
    sig(u.GetCursorPos, W.BOOL, ctypes.POINTER(W.POINT))
    sig(u.WindowFromPoint, W.HWND, W.POINT)
    sig(u.GetAncestor, W.HWND, W.HWND, W.UINT)
    sig(u.IsWindow, W.BOOL, W.HWND)
    sig(u.ShowWindow, W.BOOL, W.HWND, ctypes.c_int)
    sig(u.SetForegroundWindow, W.BOOL, W.HWND)
    sig(u.PostMessageW, W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    sig(u.IsZoomed, W.BOOL, W.HWND)
    sig(u.GetWindowRect, W.BOOL, W.HWND, ctypes.POINTER(W.RECT))
    sig(u.GetWindowDC, W.HDC, W.HWND)
    sig(u.ReleaseDC, ctypes.c_int, W.HWND, W.HDC)
    sig(u.PrintWindow, W.BOOL, W.HWND, W.HDC, W.UINT)
    sig(u.keybd_event, None, W.BYTE, W.BYTE, W.DWORD, ctypes.c_size_t)
    sig(g.CreateCompatibleDC, W.HDC, W.HDC)
    sig(g.CreateCompatibleBitmap, W.HBITMAP, W.HDC, ctypes.c_int, ctypes.c_int)
    sig(g.SelectObject, W.HGDIOBJ, W.HDC, W.HGDIOBJ)
    sig(g.DeleteObject, W.BOOL, W.HGDIOBJ)
    sig(g.DeleteDC, W.BOOL, W.HDC)
    sig(g.GetDIBits, ctypes.c_int, W.HDC, W.HBITMAP, W.UINT, W.UINT, ctypes.c_void_p, ctypes.c_void_p, W.UINT)
    sig(d.DwmGetWindowAttribute, ctypes.c_long, W.HWND, W.DWORD, ctypes.c_void_p, W.DWORD)
    _API = (u, g, d)
    return _API


def _dpi_aware() -> None:
    """Coordinates in real pixels (on a 125%/150% display, scaled ones would cut the wrong part of the screen)."""
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def list_windows() -> list[dict]:
    """Visible top-level windows with a title, front first: {"hwnd", "title", "class", "exe", "minimized"}."""
    if not supported():
        return []
    import ctypes
    from ctypes import wintypes
    _dpi_aware()
    user32, _, dwm = _api()
    try:
        import psutil
    except ImportError:
        psutil = None
    out: list[dict] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            title = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, title, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            cloaked = wintypes.DWORD(0)          # hidden Store-app windows report "visible" but are cloaked
            try:
                dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            except Exception:
                pass
            if cloaked.value or title.value in ("Program Manager",):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = ""
            if psutil is not None:
                try:
                    exe = psutil.Process(pid.value).name()
                except Exception:
                    pass
            out.append({"hwnd": hwnd, "title": title.value, "class": cls.value, "exe": exe, "pid": pid.value,
                        "minimized": bool(user32.IsIconic(hwnd))})
        except Exception:
            pass
        return True

    enum = ctypes.WinDLL("user32").EnumWindows
    enum.restype, enum.argtypes = wintypes.BOOL, [ctypes.c_void_p, wintypes.LPARAM]
    enum(each, 0)
    return out


def pointer() -> dict | None:
    """Where the mouse pointer is right now, and the window under it: {"x", "y", "window": {title, class, exe} | None}.
    Real screen pixels (any monitor; can be negative left of / above the main one). None where this can't be read."""
    if not supported():
        return None
    import ctypes
    from ctypes import wintypes
    _dpi_aware()
    user32, _, _ = _api()
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return None
    out = {"x": pt.x, "y": pt.y, "window": None}
    try:
        hwnd = user32.GetAncestor(user32.WindowFromPoint(pt), 2)          # 2 = GA_ROOT: the window, not the button inside it
        if hwnd:
            n = user32.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, title, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            pid, exe = wintypes.DWORD(), ""
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                import psutil
                exe = psutil.Process(pid.value).name()
            except Exception:
                pass
            out["window"] = {"title": title.value, "class": cls.value, "exe": exe}
    except Exception:
        pass
    return out


def _rect(hwnd) -> tuple[int, int, int, int]:
    import ctypes
    from ctypes import wintypes
    user32, _, dwm = _api()
    r = wintypes.RECT()
    # the visible frame (GetWindowRect includes an invisible resize border on Windows 10/11)
    if dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _print_window(hwnd, w: int, h: int):
    """The window draws itself into a bitmap (works when covered). -> PIL image, or None."""
    import ctypes
    from ctypes import wintypes

    from PIL import Image
    user32, gdi32, _ = _api()
    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, 2):          # PW_RENDERFULLCONTENT
            return None

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]
        bi = BITMAPINFOHEADER()
        bi.biSize, bi.biWidth, bi.biHeight = ctypes.sizeof(BITMAPINFOHEADER), w, -h   # top-down rows
        bi.biPlanes, bi.biBitCount = 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bi), 0):
            return None
        return Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def _blank(img) -> bool:
    lo, hi = img.convert("L").getextrema()
    return hi - lo < 8          # all one colour: the app didn't draw itself (some do this off-screen)


def _from_screen(hwnd, box: tuple[int, int, int, int]):
    """Bring the window to the front and copy its rectangle from the screen."""
    import mss
    from PIL import Image
    user32, _, _ = _api()
    user32.keybd_event(0x12, 0, 0, 0)          # a tap of Alt lets a background program raise a window
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.4)
    left, top, right, bottom = box
    with mss.mss() as sct:
        shot = sct.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
        return Image.frombytes("RGB", shot.size, shot.rgb)


def capture(w: dict) -> bytes:
    """PNG of one window. Raises RuntimeError with plain words if it can't."""
    if not supported():
        raise RuntimeError("capturing a single window only works on Windows for now; I can send the whole screen")
    _dpi_aware()
    user32, _, _ = _api()
    hwnd = w["hwnd"]
    if not user32.IsWindow(hwnd):
        raise RuntimeError("that window has just closed")
    was_min = bool(user32.IsIconic(hwnd))
    if was_min:
        user32.ShowWindow(hwnd, 4)             # SW_SHOWNOACTIVATE: show it without stealing focus
        time.sleep(0.5)
    try:
        left, top, right, bottom = _rect(hwnd)
        width, height = right - left, bottom - top
        if width < 20 or height < 20:
            raise RuntimeError("that window has no visible size")
        img = None
        try:
            img = _print_window(hwnd, width, height)
        except Exception:
            img = None
        if img is None or _blank(img):
            img = _from_screen(hwnd, (left, top, right, bottom))
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()
    finally:
        if was_min:
            user32.ShowWindow(hwnd, 6)         # SW_MINIMIZE: put it back as it was


# ---- opening something and finding ITS window ------------------------------------------------------------------

def bring_to_front(w: dict) -> None:
    """Restore and raise a window so it's on top for the picture."""
    if not supported():
        return
    user32, _, _ = _api()
    hwnd = w["hwnd"]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                       # SW_RESTORE
    user32.keybd_event(0x12, 0, 0, 0)                    # a tap of Alt lets a background program raise a window
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)


def wait_for_window(query: str, before: set, timeout: float = 12.0, lister=None, sleep=time.sleep) -> dict | None:
    """The window that `query` names, preferring one that wasn't open before (`before` = hwnds open then): a folder
    that was already open just comes back, a new command line is a new window. None if nothing matches in time."""
    lister = lister or list_windows
    end = time.monotonic() + timeout
    best_old = None
    while True:
        wins = lister()
        fresh = [w for w in wins if w["hwnd"] not in before]
        hit, _ = match_window(query, fresh)
        if hit is not None:
            return hit
        best_old, _ = match_window(query, wins)
        if time.monotonic() >= end:
            return best_old
        sleep(0.4)


# ---- minimise / maximise / restore / close -----------------------------------------------------------------------

SW = {"minimize": 6, "maximize": 3, "restore": 9}      # ShowWindow commands
WM_CLOSE = 0x0010
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}   # desktop and taskbar: never


def window_action(w: dict, action: str) -> None:
    """Do one thing to one window. close = ask it politely to close (like clicking X: the app can still ask to save)."""
    if not supported():
        raise RuntimeError("controlling windows only works on Windows")
    user32, _, _ = _api()
    hwnd = w["hwnd"]
    if not user32.IsWindow(hwnd):
        raise RuntimeError("that window has already closed")
    if action == "close":
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    elif action == "focus":
        bring_to_front(w)
    elif action in SW:
        user32.ShowWindow(hwnd, SW[action])
        if action != "minimize":
            bring_to_front(w)
    else:
        raise RuntimeError(f"unknown action '{action}'")


def is_tony(w: dict) -> bool:
    """Tony's own windows (his console, his dashboard page): closing them would switch Tony off."""
    exe = (w.get("exe") or "").lower()
    title = (w.get("title") or "").lower()
    return exe in ("python.exe", "pythonw.exe", "py.exe") or bool(re.search(r"\btony\b.*(dashboard|hud)|\bjarvis\b", title))
