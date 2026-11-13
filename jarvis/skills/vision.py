from __future__ import annotations

from jarvis.llm.vision import ask_vision, vision_target

from .base import Skill, SkillError
from .files import _FileSkill

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

# "the picture I sent you", "can you see my photo", "this image" (one they sent on Telegram/chat, not the screen)
SENT_PHOTO = (r"\b(pic(ture)?s?|photos?|images?|pics?|screenshots?)\b[^.?!]{0,30}\b(i|i've|i have|i just)\s+"
              r"(just\s+)?(sent|send|shared|uploaded|posted|gave)\b|\b(my|the|this|that)\s+(pic(ture)?|photo|image)\b"
              r"[^.?!]{0,20}\b(sent|attached|on telegram)\b|\bthe user sent a photo\b|\bdid you (get|receive|see) "
              r"(my|the) (pic(ture)?|photo|image)\b")


def _need_router(ctx):
    if ctx.router is None or not ctx.router.chains.get("vision"):
        raise SkillError("no vision model configured (roles.vision in config.yaml)")
    return ctx.router


class LookAtScreen(Skill):
    name = "look_at_screen"
    description = ("LOOK at the user's screen with an AI vision model and answer a question about it (errors, text, what's "
                   "open). This doesn't give the user the picture: to SEND them a screenshot, use send_screenshot.")
    keywords = "screenshot screen display see look monitor showing what's on my error message"
    parameters = {
        "type": "object",
        "properties": {
            "question": {"type": "string", "default": "Describe what's on the screen in detail, including any visible text."},
            "monitor": {"type": "integer", "minimum": 0, "description": "ONLY if they name one screen: 1 = the main (laptop) screen, 2 = the second / extended screen, 3 = a third, 0 = all in one wide picture. Leave it out otherwise: with two or more screens, every screen is sent"},
            "window": {"type": "string", "description": "only this window, e.g. 'terminal', 'chrome', words from its "
                                                        "title; empty = whole screen"},
        },
    }
    risky = True  # screens contain private data and may be sent to a cloud model
    avoid = SENT_PHOTO   # a photo they SENT isn't on the screen: never screenshot the computer to "see" it

    def describe_call(self, args: dict) -> str:
        target = vision_target(self.ctx.router) if self.ctx.router else "?"
        return f"take a screenshot and send it to {target}"

    def run(self, question: str = "Describe what's on the screen in detail, including any visible text.",
            monitor: int | None = None, window: str = "") -> str:
        router = _need_router(self.ctx)
        png, what = grab(window, monitor)
        return f"(Looked at {what}.)\n" + ask_vision(router, question, png)


def grab(window: str = "", monitor: int | None = 1) -> tuple[bytes, str]:
    """-> (PNG, what it shows in words). With `window`, ONLY that window (never quietly the whole screen).
    monitor None = every screen (one wide picture when there are two or more)."""
    if not (window or "").strip():
        if monitor is None:
            png = grab_screen(1)
            if _SCREENS["count"] > 1:
                png, monitor = grab_screen(0), 0
            else:
                monitor = 1
        else:
            png = grab_screen(monitor)
        return png, screen_name(monitor)
    from jarvis.integrations import screen_windows as sw
    if not sw.supported():
        raise SkillError("I can only capture a single window on Windows; say if the whole screen is fine")
    wins = sw.list_windows()
    best, hits = sw.match_window(window, wins)
    if best is None:                     # it may have just been opened: give it a few seconds to appear
        best = sw.wait_for_window(window, set(), timeout=6)
        wins = sw.list_windows()
        if best is not None:
            hits = [best]
    if best is None:
        names = "; ".join(sw.describe(w) for w in wins[:15]) or "none"
        raise SkillError(f"no open window matches '{window}'. Open windows: {names}. Call again with words from the "
                         "right one's title, or ask the user which one. Don't send the whole screen instead.")
    try:
        png = sw.capture(best)
    except Exception as e:
        raise SkillError(f"couldn't capture the window {sw.describe(best)}: {e}") from e
    others = f" ({len(hits) - 1} other window(s) also matched)" if len(hits) > 1 else ""
    return png, f"just the window {sw.describe(best)}{others}"


_SCREENS = {"count": 1}       # how many screens the last capture saw


def screen_name(monitor: int, count: int | None = None) -> str:
    """What the picture shows, in words (never 'your whole screen' for just the second one)."""
    count = _SCREENS["count"] if count is None else count
    if monitor == 0:
        return "all your screens together" if count > 1 else "your whole screen"
    if count <= 1:
        return "your whole screen"
    return {1: "your main screen", 2: "your second (extended) screen"}.get(monitor, f"screen {monitor}")


def grab_screen(monitor: int = 1) -> bytes:
    """A PNG of the screen (1 = main monitor, 0 = all of them)."""
    try:
        import mss
        import mss.tools

        with mss.mss() as sct:
            if monitor >= len(sct.monitors):
                n = len(sct.monitors) - 1
                raise SkillError(f"there's no screen {monitor}: Windows sees {n} screen{'' if n == 1 else 's'} right now"
                                 + (" (is the extended screen plugged in and switched on, and set to 'Extend' in "
                                    "Windows display settings?)" if n == 1 else ""))
            _SCREENS["count"] = len(sct.monitors) - 1
            shot = sct.grab(sct.monitors[monitor])
            return mss.tools.to_png(shot.rgb, shot.size)
    except SkillError:
        raise
    except Exception as e:
        raise SkillError(f"screenshot failed: {e}") from e


class DescribeImage(_FileSkill):
    name = "describe_image"
    description = "Look at an image file (photo, screenshot, diagram, receipt) and describe it or answer a question about it, including reading text in it."
    keywords = "photo picture image png jpg read text ocr receipt diagram"
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "question": {"type": "string", "default": "Describe this image in detail, including any text."}},
        "required": ["path"],
    }

    def run(self, path: str, question: str = "Describe this image in detail, including any text.") -> str:
        router = _need_router(self.ctx)
        p = self.resolve(path)
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXT:
            raise SkillError(f"not an image file: {p}")
        return ask_vision(router, question, p.read_bytes())


class LookAtSentPhoto(Skill):
    name = "look_at_sent_photo"
    description = ("See the photo/picture the user SENT you (on Telegram or in the chat) and describe it or answer a "
                   "question about it. Use for 'can you see the picture I sent?', 'what do you think of this photo?'. "
                   "Gives its saved path too (e.g. for style_image). Never use look_at_screen for a photo they sent.")
    keywords = "photo picture image i sent you sent shared telegram see my picture did you get"
    triggers = SENT_PHOTO
    trigger_only = True
    parameters = {"type": "object", "properties": {
        "question": {"type": "string", "default": "Describe this picture in detail, including any text."}}}

    def run(self, question: str = "Describe this picture in detail, including any text.") -> str:
        from pathlib import Path

        from jarvis.integrations import telegram as tg
        mem = self.ctx.memory
        path, note = None, ""
        if mem is not None and tg.pending_photo(mem).get("ids"):    # one that didn't download: try again now
            try:
                path = tg.fetch_pending_photo(mem)
                note = "(It hadn't come through before; I've downloaded it now.) "
            except Exception as e:
                raise SkillError(f"the photo the user sent still won't download from Telegram ({e}). Tell them that "
                                 "plainly and ask them to send it again (or as a file). Don't look at the screen.")
        if path is None:
            got = tg.last_photo(mem) if mem is not None else {}
            if got.get("path") and Path(got["path"]).is_file():
                path = Path(got["path"])
        if path is None:
            raise SkillError("no photo from the user has arrived. Say so plainly and ask them to send it again. "
                             "Don't look at the screen instead.")
        router = _need_router(self.ctx)
        return f"{note}(The photo they sent, saved at {path}.)\n" + ask_vision(router, question, Path(path).read_bytes())
