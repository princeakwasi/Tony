"""'From now on…', 'always…', 'never…': the user's standing rules, which Tony sees on every request."""
from __future__ import annotations

from jarvis import lessons, rules

from .base import Skill, SkillError


class MyRules(Skill):
    name = "my_rules"
    description = ("The user's STANDING RULES for Tony ('from now on…', 'always…', 'never…', 'every time…'): add one "
                   "in their own words, list them, or remove one. Saved rules are put in front of Tony on EVERY "
                   "request, so use this (not remember) for instructions about how Tony must behave.")
    keywords = "standing rule instruction from now on always never every time rules list forget rule how you must behave"
    triggers = (r"\bfrom now on\b|\b(my|your|standing|the) rules\b|\bstanding (rule|instruction)s?\b|\bwhat rules\b|"
                r"\b(forget|remove|delete|drop) (the|that|this|my) rule\b|\b(make|add|set) (it|that|this)? ?a rule\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "list", "remove"], "default": "list"},
        "rule": {"type": "string", "description": "action=add: the rule, in the user's own words"},
        "which": {"type": "string", "description": "action=remove: the rule's number, or words from it"}}}

    def run(self, action: str = "list", rule: str = "", which: str = "") -> str:
        mem = self.ctx.memory
        if action == "add":
            saved = rules.add(mem, rule)
            if not saved:
                raise SkillError("say the rule to save, in the user's words")
            return f"Saved as a standing rule; I'll see it on every request from now on: “{saved}”."
        if action == "remove":
            gone = rules.remove(mem, which or rule)
            if not gone:
                return "No rule matches that. " + rules.describe(mem)
            return "Removed: " + "; ".join(f"“{r['text']}”" for r in gone) + "."
        return rules.describe(mem)


class MyLessons(Skill):
    name = "my_lessons"
    description = ("What Tony has LEARNED from the user's corrections ('that isn't what I wanted, I said…'): list the "
                   "lessons, or forget one (by number or words) when it was learned wrong. Lessons are saved "
                   "automatically after a correction and shown to Tony on similar requests.")
    keywords = "lessons learned corrections what have you learned forget lesson remember correction mistakes"
    triggers = (r"\bwhat (have|did) you learn(ed|t)?\b|\b(my|your|the) lessons?\b|\bforget (that |the |this )?lesson\b|"
                r"\blessons? (from|you)\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "forget"], "default": "list"},
        "which": {"type": "string", "description": "action=forget: the lesson's number, words from it, or 'all'"}}}

    def run(self, action: str = "list", which: str = "") -> str:
        mem = self.ctx.memory
        if action == "forget":
            gone = lessons.remove(mem, which)
            if not gone:
                return "No lesson matches that. " + lessons.describe(mem)
            return f"Forgotten {len(gone)} lesson(s): " + "; ".join(f"“{r['asked'][:80]}”" for r in gone) + "."
        return lessons.describe(mem)
