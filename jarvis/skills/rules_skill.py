"""'From now on…', 'always…', 'never…': the user's standing rules, which Tony sees on every request."""
from __future__ import annotations

from jarvis import dictionary, lessons, rules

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


class MyWords(Skill):
    name = "my_words"
    description = ("The user's OWN WORDS and what they mean ('the dashboard' = Blogger's stats page, 'my writing app' = "
                   "Notepad): action=list shows them all, 'explain' says what Tony takes ONE phrase to mean, 'add' "
                   "saves 'when I say X I mean Y', 'forget' removes one. Use when they ask what Tony thinks a phrase "
                   "means, or tell him what they mean by one.")
    keywords = "when I say I mean what do you think means my words dictionary phrase meaning forget what means"
    triggers = (r"\bwhen i say\b.{1,60}\bi mean\b|\bwhat do you (think|understand).{1,60}\bmeans?\b|\bby .{1,40} i mean\b|"
                r"\bforget what .{1,60} means\b|\b(my|your) (words|dictionary)\b|\bwhat do(es)? .{1,40} mean to you\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "explain", "add", "forget"], "default": "list"},
        "phrase": {"type": "string", "description": "the user's word or phrase"},
        "means": {"type": "string", "description": "action=add: what they mean by it, in their words"}}}

    def run(self, action: str = "list", phrase: str = "", means: str = "") -> str:
        mem = self.ctx.memory
        if action == "add":
            got = dictionary.add(mem, phrase, means)
            if not got:
                raise SkillError("say both the phrase and what it means")
            return f"Saved: when you say “{got[0]}”, you mean {got[1]}. I'll see this whenever you use it."
        if action == "forget":
            if not dictionary.remove(mem, phrase):
                return "I have no special meaning saved for that. " + dictionary.describe(mem)
            return f"Forgotten: “{phrase.strip()}” has no special meaning for me any more."
        if action == "explain" or phrase:
            return dictionary.describe(mem, phrase) + "\n(Tell the user this as it is.)"
        return dictionary.describe(mem) + "\n(Tell the user this as it is.)"


class LearningReview(Skill):
    name = "learning_review"
    description = ("What Tony LEARNED this week: new lessons from the user's corrections and from his own mistakes, new "
                   "words, new rules, what kept going wrong, and remembered facts that may be out of date, each with "
                   "how to remove it. He also sends this by himself once a week.")
    keywords = "weekly review what did you learn this week learned lately mistakes summary learning report"
    direct = (r"\b(weekly|this week'?s?) (review|learning|lessons)\b|\bwhat (did|have) you learn(ed|t)? (this|last) week\b|"
              r"\blearning (review|report)\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis import review
        return review.build(self.ctx.memory) or ("Nothing new this week: no corrections, no mistakes I caught, no new "
                                                 "words or rules, and nothing I remember looks out of date.")


class AboutMe(Skill):
    name = "about_me"
    description = ("Facts about TONY HIMSELF, from his real tools and the explanations in his own parts: action='can' "
                   "(with `about`: can he do this? which tools do it), 'how' (how one of his features works: watching "
                   "pages, self-repair, updates, learning, approvals...), 'manual' (the whole manual as "
                   "a file sent to the user). Use for 'are you able to…', 'do you have a tool for…', 'how does your … "
                   "work', 'how do you learn/update/decide'. Answer ONLY from what it returns.")
    keywords = ("are you able can you do do you have a tool ability how does your work how do you learn update decide "
                "remember your manual about yourself explain yourself features")
    triggers = (r"\bare you able to\b|\bdo you have (a|an|the|any) (tool|ability|feature|way|skill)\b|\byour manual\b|"
                r"\bhow do(es)? (your|you) .{0,60}\b(work|learn|update|decide|remember|check|fix|watch|choose)\b|"
                r"\bhow do you (work|learn|update|decide|remember)\b|\bexplain (yourself|how you)\b|\babout yourself\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["can", "how", "manual"], "default": "can"},
        "about": {"type": "string", "description": "what they ask about, in their words"}}}

    def run(self, action: str = "can", about: str = "") -> str:
        from jarvis import selfknowledge as sk
        reg = self.ctx.registry
        if reg is None:
            raise SkillError("I can't look at my own tools right now")
        about = about or getattr(self.ctx, "user_text", "")
        if action == "manual":
            from jarvis import channels
            from jarvis.config import expand
            folder = expand((self.ctx.config or {}).get("python", {}).get("workdir", "~/jarvis-workspace")) / "reports"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "Tony-manual.txt"
            path.write_text(sk.manual(reg), encoding="utf-8")
            where = channels.send_file(str(path), "Tony's manual: how each part of me works, and every tool")
            return (f"I've sent you my manual on {where}." if where else f"My manual is saved at {path}.") + \
                   " It's made from my real tools and parts, so it's current as of now."
        if action == "how":
            return sk.how(about) + "\n(Answer only from this; say so if it doesn't cover what they asked.)"
        return sk.can(reg, about) + "\n(Answer only from this. If a tool is listed, you CAN: offer to do it or do it.)"
