from __future__ import annotations

from .base import Skill


class AskUser(Skill):
    name = "ask_user"
    description = ("Ask the user a question and wait for their answer before continuing. Use when a missing detail would change "
                   "the result (which one, when exactly, how much, their preference) or a date looks wrong. Offer options when "
                   "there are a few obvious choices. Don't use it for things you can sensibly assume (state the assumption "
                   "instead) or to confirm risky actions (that happens automatically).")
    keywords = "ask clarify question which unsure ambiguous confirm preference"
    always_offer = True
    parameters = {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "one short, specific question"},
            "options": {"type": "array", "items": {"type": "string"}, "maxItems": 6, "description": "optional choices"},
        },
        "required": ["question"],
    }

    def run(self, question: str, options: list[str] | None = None) -> str:
        if self.ctx.ask is None:
            return "The user isn't available to answer right now. Make the most reasonable assumption, say what you assumed, and continue."
        from jarvis.channels import waiting_on_user
        with waiting_on_user():                         # the stuck-tool watchdog doesn't count this wait
            answer = (self.ctx.ask(question, options or []) or "").strip()
        if not answer:
            return "The user didn't answer. Make a reasonable assumption, state it, and continue."
        return f"The user answered: {answer}"
