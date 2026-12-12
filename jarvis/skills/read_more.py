"""read_more: read the rest of a long result that was cut off (see jarvis/spill.py)."""
from __future__ import annotations

from jarvis import spill

from .base import Skill, SkillError


class ReadMore(Skill):
    name = "read_more"
    description = ("Read more of a long result that was cut off (a web page, file, document, email or command "
                   "output). Pass the ref it gave (like r1a2b3c4d) and where to start, or a word or phrase to find "
                   "in it. Use it instead of fetching or reading the same thing again.")
    keywords = "read more rest of the page continue remaining part next part cut off truncated long text find in it"
    triggers = r"\b(read (the )?(rest|more)|the rest of (it|the (page|file|document|article|email))|keep reading|r[0-9a-f]{8})\b"
    parameters = {"type": "object", "properties": {
        "ref": {"type": "string", "description": "the reference the cut-off result gave, like r1a2b3c4d"},
        "start": {"type": "integer", "minimum": 0, "description": "character position to read from"},
        "find": {"type": "string", "description": "a word or phrase to look for in the whole text"}},
        "required": ["ref"]}

    def run(self, ref: str, start: int = 0, find: str = "") -> str:
        try:
            return spill.read(ref, start=start, find=find or "")
        except LookupError as e:
            raise SkillError(str(e)) from e
