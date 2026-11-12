"""Give the user things where they're talking to Tony: a screenshot of their screen, or a file from the computer.
On Telegram it arrives as a photo/file in the chat; on the dashboard it appears under the reply."""
from __future__ import annotations

import datetime as dt

from jarvis import channels
from jarvis.config import expand

from .base import Skill, SkillError
from .files import _FileSkill

NO_CHANNEL = ("(I can only send it while you're chatting with me on Telegram or the dashboard; in voice mode it's "
              "just saved.)")


class SendScreenshot(Skill):
    name = "send_screenshot"
    description = ("Take a screenshot and SEND THE PICTURE to the user (on Telegram as a photo, on the dashboard under the "
                   "reply). If they name a window or app ('the terminal', 'cmd', 'Chrome', 'the ollama download'), pass it "
                   "as `window` so ONLY that window is captured; leave it empty for the whole screen. It doesn't describe "
                   "it: only use look_at_screen if they also ask what's on it.")
    keywords = "send screenshot screen shot picture of my screen capture show me my screen send it here photo of screen"
    triggers = (r"\bscreen ?shot\b|\b(snap|capture|grab|send|show)\b.*\bscreen\b|\b(picture|photo|image) of (my|the) "
                r"screen\b")
    parameters = {"type": "object", "properties": {
        "window": {"type": "string", "description": "only this window: 'terminal', 'cmd', 'chrome', or words from its "
                                                    "title; empty = whole screen"},
        "monitor": {"type": "integer", "minimum": 0, "default": 1, "description": "1 = main screen, 0 = all screens"}}}

    def describe_call(self, args: dict) -> str:
        return f"send you a screenshot of {args.get('window') or 'your screen'}"

    def run(self, window: str = "", monitor: int = 1) -> str:
        from .vision import grab
        png, what = grab(window, monitor)
        folder = expand((self.ctx.config or {}).get("python", {}).get("workdir", "~/jarvis-workspace")) / "screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now()
        path = folder / f"screen-{now:%Y%m%d-%H%M%S}.png"
        path.write_bytes(png)
        try:
            caption = (f"{what[0].upper()}{what[1:]} at {now:%H:%M}")[:200]
            where = channels.send_file(str(path), caption)
        except Exception as e:
            raise SkillError(f"took the screenshot ({path}) but couldn't send it: {e}") from e
        if where:
            return (f"Sent a screenshot of {what} to the user on {where}. Tell them exactly that (whole screen or which "
                    "window); don't describe it unless they asked what's on it.")
        return f"Took a screenshot of {what} and saved it to {path}. {NO_CHANNEL}"


class SendFileToMe(_FileSkill):
    name = "send_file_to_me"
    description = ("SEND a file from the computer to the user (on Telegram as a file/photo, on the dashboard as a link): "
                   "a document, PDF, photo, song, report. Give its path (find it first with search_files if needed). "
                   "Files holding keys or passwords are never sent.")
    keywords = "send me the file send it to me share file to my phone telegram document pdf photo song report attach"
    triggers = r"\bsend (it|that|this|them|the \w+|me)\b.*\b(file|pdf|document|photo|picture|song|mp3|report|here|phone|telegram)\b"
    parameters = {"type": "object", "properties": {
        "path": {"type": "string", "description": "the file's path or name"}}, "required": ["path"]}

    def run(self, path: str) -> str:
        p = self.resolve(path)
        if not p.is_file():
            raise SkillError(f"no file at {p} (search_files can find it by name)")
        if p.stat().st_size > 50 * 2**20:
            raise SkillError(f"{p.name} is over 50 MB, too big to send on Telegram")
        try:
            where = channels.send_file(str(p), p.name)
        except Exception as e:
            raise SkillError(f"couldn't send {p.name}: {e}") from e
        if where:
            return f"Sent {p.name} to you on {where}."
        return f"{p.name} is at {p}. {NO_CHANNEL}"
