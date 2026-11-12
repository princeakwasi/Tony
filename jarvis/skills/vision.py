from __future__ import annotations

from jarvis.llm.vision import ask_vision, vision_target

from .base import Skill, SkillError
from .files import _FileSkill

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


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
            "monitor": {"type": "integer", "minimum": 0, "default": 1, "description": "1 = primary, 0 = all monitors"},
        },
    }
    risky = True  # screens contain private data and may be sent to a cloud model

    def describe_call(self, args: dict) -> str:
        target = vision_target(self.ctx.router) if self.ctx.router else "?"
        return f"take a screenshot and send it to {target}"

    def run(self, question: str = "Describe what's on the screen in detail, including any visible text.", monitor: int = 1) -> str:
        router = _need_router(self.ctx)
        return ask_vision(router, question, grab_screen(monitor))


def grab_screen(monitor: int = 1) -> bytes:
    """A PNG of the screen (1 = main monitor, 0 = all of them)."""
    try:
        import mss
        import mss.tools

        with mss.mss() as sct:
            if monitor >= len(sct.monitors):
                raise SkillError(f"monitor {monitor} not found ({len(sct.monitors) - 1} available)")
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
