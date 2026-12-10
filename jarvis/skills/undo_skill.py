"""'Undo that' — Tony takes back his own last action when it was a mistake."""
from __future__ import annotations

from jarvis import undo

from .base import Skill, SkillError, report


class Undo(Skill):
    name = "undo"
    description = ("Take back Tony's OWN last action when it was a mistake: delete a Blogger draft he just saved, put "
                   "a file back the way it was, undo a move, or remove a folder he just made. action=list shows what "
                   "can be taken back (newest first); action=undo takes back the most recent one, or the one named by "
                   "`which` (an id from the list, or words from it). It only reverses things Tony did and recorded "
                   "here — it never deletes or changes anything else on the computer or the blog.")
    keywords = ("undo take back revert reverse undo that mistake oops that was wrong delete the draft you just made "
                "put it back the way it was cancel the last thing you did last action")
    triggers = (r"\b(undo|take (that|it) back|revert|put (it|that) back the way|that was a mistake|that was wrong|"
                r"oops)\b|\bdelete the draft you (just )?(made|saved|created)\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["undo", "list"], "default": "undo"},
        "which": {"type": "string", "description": "which action to take back: an id from the list, or words from "
                                                   "it (e.g. 'the draft'); empty = the most recent action"}}}

    def is_risky(self, args: dict) -> bool:
        return args.get("action", "undo") != "list"

    def precheck(self, args: dict) -> str | None:
        if args.get("action", "undo") == "list":
            return None
        if undo.find(self.ctx.memory, args.get("which", "")) is None:
            return "there's nothing I can take back right now (I only undo actions I did and recorded)"
        return None

    def describe_call(self, args: dict) -> str:
        if args.get("action", "undo") == "list":
            return "list the actions that can be taken back"
        e = undo.find(self.ctx.memory, args.get("which", ""))
        return f"undo: {e['what']}" if e else "undo the last action"

    def run(self, action: str = "undo", which: str = "") -> str:
        mem = self.ctx.memory
        if action == "list":
            rows = undo.recent(mem, 10)
            if not rows:
                return "There's nothing I can take back right now."
            return ("I can take these back (newest first):\n"
                    + "\n".join(f"- [{r['id']}] {r['what']} ({r['when']})" for r in rows))
        e = undo.find(mem, which)
        if e is None:
            raise SkillError("there's nothing I can take back right now (I only undo actions I did and recorded)")
        try:
            msg = undo.reverse(self.ctx, e)
        except undo.UndoError as ex:
            raise SkillError(str(ex)) from ex
        undo.mark_undone(mem, e["id"])
        return report(f"Done — I took that back. {msg}")
