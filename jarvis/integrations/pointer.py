"""Clicking things Tony can only SEE (a window that isn't his browser: the user's own Chrome, an app, a dialog):
bring the window forward, take its picture, ask the vision model where the thing is (on a 0-1000 scale, which survives
the picture being shrunk), turn that into a screen position and click there."""
from __future__ import annotations

import json
import re
import time

LOCATE = """This is a screenshot of {what}. Find this on it: "{target}".

Reply with JSON only:
{{"found": true or false, "x": <centre, 0-1000 from the LEFT edge>, "y": <centre, 0-1000 from the TOP edge>,
  "label": "the exact text or a short description of the thing you found",
  "other_matches": <how many other things could also be meant, 0 if none>}}
The whole image is 1000 x 1000 on this scale whatever its real size. If it isn't visible, "found": false and say in
"label" what is visible instead (e.g. 'a menu', 'it may need scrolling')."""


class PointerError(RuntimeError):
    pass


def parse_point(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    if "box_2d" in d and not ("x" in d and "y" in d):                     # Gemini's own [ymin, xmin, ymax, xmax]
        try:
            y0, x0, y1, x1 = (float(v) for v in d["box_2d"])
            d.update(x=(x0 + x1) / 2, y=(y0 + y1) / 2, found=True)
        except (TypeError, ValueError):
            pass
    try:
        x, y = float(d.get("x")), float(d.get("y"))
    except (TypeError, ValueError):
        return {"found": False, "label": str(d.get("label") or "")}
    if not d.get("found", True) or not (0 <= x <= 1000 and 0 <= y <= 1000):
        return {"found": False, "label": str(d.get("label") or "")}
    return {"found": True, "x": x, "y": y, "label": str(d.get("label") or ""),
            "others": int(d.get("other_matches") or 0) if str(d.get("other_matches") or "0").isdigit() else 0}


def to_screen(point: dict, box: tuple[int, int, int, int]) -> tuple[int, int]:
    left, top, right, bottom = box
    return (round(left + point["x"] / 1000 * (right - left)), round(top + point["y"] / 1000 * (bottom - top)))


def monitor_box(monitor: int) -> tuple[int, int, int, int]:
    import mss
    with mss.mss() as sct:
        if monitor >= len(sct.monitors):
            raise PointerError(f"there's no screen {monitor}")
        m = sct.monitors[monitor]
        return m["left"], m["top"], m["left"] + m["width"], m["top"] + m["height"]


def changed(before: bytes, after: bytes) -> bool | None:
    """Did the picture change between two screenshots? None when it can't be told (different sizes, no image
    library). Small differences (a blinking cursor, the clock) don't count."""
    if not before or not after:
        return None
    if before == after:
        return False
    try:
        import io

        from PIL import Image, ImageChops
        a = Image.open(io.BytesIO(before)).convert("L").resize((160, 100))
        b = Image.open(io.BytesIO(after)).convert("L").resize((160, 100))
        diff = ImageChops.difference(a, b).point(lambda v: 255 if v > 24 else 0)
        return sum(diff.histogram()[255:]) / (160 * 100) > 0.004
    except Exception:
        return None


def click_on(router, target: str, window: str = "", monitor: int = 1, button: str = "left", double: bool = False,
             ask=None, sw=None, control=None, sleep=time.sleep) -> dict:
    """-> {"clicked": label, "where": words, "at": (x, y), "after": window title after the click}"""
    from jarvis.llm.vision import ask_vision
    if sw is None:
        from jarvis.integrations import screen_windows as sw
    if control is None:
        from jarvis.integrations import control
    ask = ask or (lambda question, png: ask_vision(router, question, png))
    if not sw.supported():
        raise PointerError("clicking on the screen only works on Windows")
    win = None
    if window:
        win, _ = sw.match_window(window, sw.list_windows())
        if win is None:
            win = sw.wait_for_window(window, set(), timeout=4)
        if win is None:
            raise PointerError(f"no open window matches '{window}'")
        if sw.is_tony(win):
            raise PointerError("that's my own window: I won't click in it")
        sw.bring_to_front(win)
        sleep(0.7)
        png = sw.capture(win)
        box = sw._rect(win["hwnd"])
        where = sw.describe(win)
    else:
        from jarvis.skills.vision import grab_screen
        png = grab_screen(monitor)
        box = monitor_box(monitor)
        where = "your screen" if monitor == 1 else f"screen {monitor}"
    point = parse_point(ask(LOCATE.format(what=where, target=target), png))
    if not point["found"]:
        seen = f" (I can see: {point['label']})" if point.get("label") else ""
        raise PointerError(f"I couldn't find '{target}' in {where}{seen}")
    x, y = to_screen(point, box)
    left, top, right, bottom = box
    if not (left <= x < right and top <= y < bottom):
        raise PointerError("the spot I found is outside the window, so I didn't click")
    control.click(x, y, button=button, double=double)
    sleep(1.5)
    after = ""
    moved = None                                  # verify: did anything on the screen actually change?
    try:
        if win is not None:
            now = next((w for w in sw.list_windows() if w["hwnd"] == win["hwnd"]), None)
            after = (now or {}).get("title", "")
            moved = True if now is None else changed(png, sw.capture(now))   # the window closed = it changed
        else:
            from jarvis.skills.vision import grab_screen
            moved = changed(png, grab_screen(monitor))
    except Exception:
        moved = None
    return {"clicked": point["label"] or target, "where": where, "at": (x, y), "after": after,
            "others": point.get("others", 0), "changed": moved}
