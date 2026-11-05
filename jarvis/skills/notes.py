from __future__ import annotations

from .base import Skill, SkillError


class AddNote(Skill):
    name = "add_note"
    keywords = "note down jot todo write down idea"
    description = "Save a note, idea, todo or reminder text for the user to look up later."
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}, "tags": {"type": "string", "description": "comma separated, optional"}},
        "required": ["text"],
    }

    def run(self, text: str, tags: str = "") -> str:
        nid = self.ctx.memory.add_note(text, tags)
        return f"Saved note #{nid}."


class SearchNotes(Skill):
    name = "search_notes"
    keywords = "notes note about saved jotted my notes find"
    description = "Search or list the user's saved notes, todos and ideas. Empty query lists recent notes."
    parameters = {"type": "object", "properties": {"query": {"type": "string", "default": ""}}}

    def run(self, query: str = "") -> str:
        notes = self.ctx.memory.search_notes(query)
        if not notes:
            return "No notes found."
        return "\n".join(f"#{n['id']} [{n['created'][:10]}] {n['text']}" + (f"  (tags: {n['tags']})" if n["tags"] else "") for n in notes)


class DeleteNote(Skill):
    name = "delete_note"
    description = "Delete a saved note by its number."
    parameters = {"type": "object", "properties": {"note_id": {"type": "integer"}}, "required": ["note_id"]}
    risky = True

    def run(self, note_id: int) -> str:
        if not self.ctx.memory.delete_note(note_id):
            raise SkillError(f"no note #{note_id}")
        return f"Deleted note #{note_id}."
