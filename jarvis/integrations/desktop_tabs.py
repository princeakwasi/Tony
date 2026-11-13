"""Tabs in the user's OWN browsers (their everyday Chrome, Edge, Firefox...), which Tony can't read directly: only the
window title shows, and it is the title of the tab in front. To find a tab, Tony brings the window forward and steps
through its tabs with Ctrl+Tab, reading the title each time, until the right one is in front (or he's been round
once). Windows only."""
from __future__ import annotations

import re
import time

BROWSER_EXES = {"chrome.exe": "Chrome", "msedge.exe": "Edge", "firefox.exe": "Firefox", "brave.exe": "Brave",
                "opera.exe": "Opera", "vivaldi.exe": "Vivaldi"}
SUFFIX = re.compile(r"\s+[-—–]\s+(?:(?:Personal|Work|Profile \d+|InPrivate|Incognito)\s+[-—–]\s+)?(Google Chrome|Microsoft​? "
                    r"Edge|Mozilla Firefox|Brave|Opera|Vivaldi)\s*$")
MAX_TABS = 40


def tab_title(window_title: str) -> str:
    """'Inbox (3) - Gmail - Google Chrome' -> 'Inbox (3) - Gmail'"""
    return SUFFIX.sub("", window_title or "").strip()


def is_tony_window(w: dict) -> bool:
    """Tony's own Edge window (remote-controlled): its tabs are read properly with browser_tabs instead."""
    try:
        import psutil
        cmd = " ".join(psutil.Process(w.get("pid") or 0).cmdline())
        return "--remote-debugging-port" in cmd
    except Exception:
        return False


def browser_windows(lister=None, skip_tony: bool = True) -> list[dict]:
    from jarvis.integrations import screen_windows as sw
    wins = (lister or sw.list_windows)()
    out = [w for w in wins if (w.get("exe") or "").lower() in BROWSER_EXES and tab_title(w.get("title", ""))]
    return [w for w in out if not (skip_tony and is_tony_window(w))]


def describe_windows(lister=None) -> list[str]:
    return [f"{BROWSER_EXES[(w.get('exe') or '').lower()]} window, showing “{tab_title(w['title'])[:70]}”"
            for w in browser_windows(lister)]


def switch_to(which: str, lister=None, raise_=None, press=None, sleep=time.sleep) -> dict | None:
    """Bring the tab that matches `which` to the front in one of the user's browser windows.
    -> {"browser", "title", "hwnd", "steps"} or None if no tab matches."""
    from jarvis.integrations import control
    from jarvis.integrations import screen_windows as sw
    from jarvis.integrations.browser import tab_score
    lister = lister or sw.list_windows
    raise_ = raise_ or sw.bring_to_front
    press = press or control.press

    def title_of(hwnd) -> str:
        for w in lister():
            if w["hwnd"] == hwnd:
                return tab_title(w.get("title", ""))
        return ""

    for w in browser_windows(lister):
        hwnd = w["hwnd"]
        first = tab_title(w["title"])
        if tab_score(which, first) > 0:
            raise_(w)
            return {"browser": BROWSER_EXES[w["exe"].lower()], "title": first, "hwnd": hwnd, "steps": 0}
        raise_(w)
        sleep(0.4)
        seen = [first]
        for step in range(1, MAX_TABS + 1):
            press("ctrl+tab")
            sleep(0.35)
            now = title_of(hwnd)
            if not now:
                break
            if tab_score(which, now) > 0:
                return {"browser": BROWSER_EXES[w["exe"].lower()], "title": now, "hwnd": hwnd, "steps": step}
            if now == first:
                break                                        # back at the first tab: been all the way round
            seen.append(now)
    return None
