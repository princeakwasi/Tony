"""Seeing the user's mouse: where the pointer is and what's under it, asked for by voice or text ("where's my mouse?",
"what am I pointing at?"). Read only when asked, one moment at a time: nothing watches or records the pointer."""
from __future__ import annotations

import io

from .base import Skill, SkillError
from .vision import _need_router, ask_vision, vision_target

TRIGGERS = (r"\b(where('s| is)|see|find|show)\b[^.?!\n]{0,20}\b(my |the )?(mouse|cursor|pointer)\b"
            r"|\b(my|the) (mouse|cursor|pointer)\b[^.?!\n]{0,30}\b(is|are|at|on|over|pointing)\b"
            r"|\bwhat('s| is| am i)\b[^.?!\n]{0,25}\b(pointing|hovering|under (my|the) (mouse|cursor|pointer)|(mouse|cursor|pointer) (is )?(on|over|at))\b"
            r"|\bwhat am i (pointing|hovering)|\b(this|that) (button|link|icon|menu|tab)\b|\bclick (on )?(this|here)\b")


def _need_pointer(sw) -> dict:
    if not sw.supported():
        raise SkillError("I can read where the mouse is only on Windows (the laptop Tony runs on); here I can't.")
    p = sw.pointer()
    if p is None:
        raise SkillError("Windows wouldn't tell me where the mouse is right now (a locked screen or a secure prompt can do this).")
    return p


def _where(p: dict) -> str:
    w = p.get("window")
    over = ""
    if w:
        app = (w.get("exe") or "").removesuffix(".exe") or "an app"
        over = f", over {app}" + (f" (\"{w['title']}\")" if w.get("title") else "")
    return f"The mouse pointer is at x={p['x']}, y={p['y']} on the screen{over}."


class MousePosition(Skill):
    name = "mouse_position"
    description = ("Where the user's MOUSE pointer is right now (x, y on the screen) and which window/app it is over. "
                   "Use for 'where's my mouse?', 'which window am I on?'. To say what they are pointing AT, use what_am_i_pointing_at.")
    keywords = "mouse cursor pointer where is my mouse position hovering which window under"
    triggers = TRIGGERS
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis.integrations import screen_windows as sw
        return _where(_need_pointer(sw))


class WhatAmIPointingAt(Skill):
    name = "what_am_i_pointing_at"
    description = ("LOOK at what is under the user's mouse pointer (the part of the screen around it, with the pointer "
                   "marked) and answer: 'what am I pointing at?', 'what is this button?', 'read what's under my cursor'. "
                   "Works while the user is talking to you, since it reads the pointer at that moment.")
    keywords = "pointing hovering under my mouse cursor pointer what is this button read this click here look here"
    triggers = TRIGGERS
    risky = True        # a piece of the screen goes to a cloud vision model, like look_at_screen
    parameters = {"type": "object", "properties": {
        "question": {"type": "string", "default": "What is under the marked mouse pointer? Say what it is and read any text on or next to it."}}}

    def describe_call(self, args: dict) -> str:
        target = vision_target(self.ctx.router) if self.ctx.router else "?"
        return f"take a picture of the area around the mouse and send it to {target}"

    def run(self, question: str = "What is under the marked mouse pointer? Say what it is and read any text on or next to it.") -> str:
        from jarvis.integrations import screen_windows as sw
        router = _need_router(self.ctx)
        p = _need_pointer(sw)
        png = crop_around(p["x"], p["y"])
        return (f"({_where(p)} The picture is the area around it; the pointer is the red ring.)\n"
                + ask_vision(router, question, png))


def crop_around(x: int, y: int, w: int = 640, h: int = 420) -> bytes:
    """A PNG of the screen area around (x, y) with a red ring on the pointer (screen grabs don't include it)."""
    try:
        import mss
        from PIL import Image, ImageDraw
        with mss.mss() as sct:
            mon = next((m for m in sct.monitors[1:] if m["left"] <= x < m["left"] + m["width"]
                        and m["top"] <= y < m["top"] + m["height"]), sct.monitors[1])
            left = min(max(x - w // 2, mon["left"]), mon["left"] + mon["width"] - min(w, mon["width"]))
            top = min(max(y - h // 2, mon["top"]), mon["top"] + mon["height"] - min(h, mon["height"]))
            shot = sct.grab({"left": left, "top": top, "width": min(w, mon["width"]), "height": min(h, mon["height"])})
            img = Image.frombytes("RGB", shot.size, shot.rgb)
        cx, cy = x - left, y - top
        d = ImageDraw.Draw(img)
        d.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), outline=(255, 0, 0), width=3)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
    except Exception as e:
        raise SkillError(f"couldn't take the picture around the mouse: {e}") from e
