"""User-taught routines: 'when I say morning routine, do X, Y, Z'. Jarvis learns new workflows without code."""
from __future__ import annotations

from jarvis.memory.personal import personal

from .base import Skill, SkillError


class SaveProcedure(Skill):
    name = "save_procedure"
    description = ("Teach Jarvis a named routine/workflow to reuse later, e.g. 'morning routine' = check weather, calendar, "
                   "unread email. Use when the user says 'when I say X, do Y' or 'remember how to do X'.")
    keywords = "routine workflow teach learn procedure when I say steps macro automate habit"
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "steps": {"type": "string", "description": "numbered steps, in plain language, naming tools where useful"},
            "description": {"type": "string", "default": ""},
        },
        "required": ["name", "steps"],
    }

    def run(self, name: str, steps: str, description: str = "") -> str:
        created = personal(self.ctx.memory).save_procedure(name.strip(), steps.strip(), description)
        return f"{'Learned' if created else 'Updated'} routine '{name}'."


class GetProcedure(Skill):
    name = "run_procedure"
    description = "Look up a routine the user taught you (by name) and get its steps, so you can carry them out now with your tools."
    keywords = "routine workflow do my run start procedure"
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    def run(self, name: str) -> str:
        pd = personal(self.ctx.memory)
        p = pd.get_procedure(name)
        if not p:
            names = ", ".join(x["name"] for x in pd.list_procedures()) or "none"
            raise SkillError(f"no routine called '{name}'. Known routines: {names}")
        return (f"Routine '{p['name']}':\n{p['steps']}\n\n"
                "Carry out these steps now, in order, using your tools. Then give the user one combined answer.")


class ListProcedures(Skill):
    name = "list_procedures"
    description = "List the routines/workflows the user has taught Jarvis."
    keywords = "routines workflows procedures what can you do taught"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        ps = personal(self.ctx.memory).list_procedures()
        return "\n".join(f"- {p['name']}" + (f": {p['description']}" if p["description"] else "") for p in ps) or "No routines yet."


class DeleteProcedure(Skill):
    name = "delete_procedure"
    description = "Delete a routine the user taught Jarvis."
    keywords = "forget routine remove workflow"
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    risky = True

    def run(self, name: str) -> str:
        if not personal(self.ctx.memory).delete_procedure(name):
            raise SkillError(f"no routine called '{name}'")
        return f"Deleted routine '{name}'."
