from __future__ import annotations

from .base import Skill


class Remember(Skill):
    name = "remember"
    description = "Store a lasting fact about the user (preference, name, project, goal) when they explicitly ask you to remember something."
    parameters = {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}

    def run(self, fact: str) -> str:
        m = self.ctx.memory
        related = m.related_facts(fact)
        fid, created = m.upsert_fact(fact, source="explicit")
        # If it looks like it updates something I already knew, say so and offer to replace it.
        others = [r for r in related if r["id"] != fid]
        if created and others:
            return (f"Remembered (fact #{fid}). This looks related to: "
                    + "; ".join(f"#{r['id']} \"{r['text']}\"" for r in others[:3])
                    + ". If the new one replaces an old one, tell me which number to forget, or say 'replace #<id>'.")
        return f"{'Remembered' if created else 'Updated memory'} (fact #{fid})."


class Recall(Skill):
    name = "recall"
    keywords = "remember discussed talked last week before previously"
    description = "Search long-term memory and past conversations, e.g. 'what did we discuss about X', 'what do you know about me'."
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}

    def run(self, query: str) -> str:
        m = self.ctx.memory
        facts = m.relevant_facts(query, k=8)
        summaries = m.search_summaries(query, limit=4)
        msgs = m.search_messages(query, limit=6)
        parts = []
        if facts:
            parts.append("Known facts:\n" + "\n".join(f"- {f['text']}" for f in facts))
        if summaries:
            parts.append("From past conversations:\n" + "\n".join(f"[{s['started'][:10]}] {s['summary']}" for s in summaries))
        if msgs:
            parts.append("Message excerpts:\n" + "\n".join(f"[{x['ts'][:16]}] {x['role']}: {x['content'][:250]}" for x in msgs))
        return "\n\n".join(parts) or "Nothing found in memory."


class ListMemories(Skill):
    name = "list_memories"
    description = "Show what Jarvis has stored in long-term memory about the user (optionally filtered), with ids."
    keywords = "what do you know about me memories stored facts profile"
    parameters = {"type": "object", "properties": {"query": {"type": "string", "default": ""}}}

    def run(self, query: str = "") -> str:
        m = self.ctx.memory
        facts = m.relevant_facts(query, k=30) if query else m.list_facts()
        return "\n".join(f"#{f['id']} {f['text']}" for f in facts) or "No memories stored."


class ForgetMemory(Skill):
    name = "forget_memory"
    description = "Delete a stored fact from long-term memory by its id (find ids with list_memories)."
    keywords = "forget delete memory remove fact wrong"
    parameters = {"type": "object", "properties": {"memory_id": {"type": "integer"}}, "required": ["memory_id"]}
    risky = True

    def run(self, memory_id: int) -> str:
        from .base import SkillError
        if not self.ctx.memory.delete_fact(memory_id):
            raise SkillError(f"no memory #{memory_id}")
        return f"Forgot memory #{memory_id}."


class ReviewMemory(Skill):
    name = "review_memory"
    description = ("Show everything Jarvis has stored about the user, grouped, so they can confirm or correct it. Use for a "
                   "memory check-up or when the user asks what you know. Marks the periodic review as done.")
    keywords = "review memory check what do you know about me confirm correct outdated clean up profile audit"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        import datetime as dt

        m = self.ctx.memory
        facts = m.list_facts()
        m.kv_set("last_memory_review", dt.date.today().isoformat())
        if not facts:
            return "I haven't stored anything about you yet."
        lines = [f"#{f['id']} {f['text']}" + (" (you told me directly)" if f["source"] == "explicit" else "") for f in facts]
        return ("Here's what I remember about you:\n" + "\n".join(lines)
                + "\n\nIs any of it wrong or out of date? Tell me what to fix or forget (by number), "
                "and present this to the user as a friendly check, not a list dump.")


class ReplaceMemory(Skill):
    name = "replace_memory"
    description = "Correct a stored fact: replace one or more old memories (by id) with a corrected one. Use when the user says something changed or a memory is wrong."
    keywords = "replace update correct fix memory changed moved no longer outdated wrong actually"
    parameters = {
        "type": "object",
        "properties": {
            "old_ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "description": "memory ids to replace"},
            "new_fact": {"type": "string", "description": "the corrected fact"},
        },
        "required": ["old_ids", "new_fact"],
    }

    def run(self, old_ids: list[int], new_fact: str) -> str:
        from .base import SkillError

        m = self.ctx.memory
        known = {f["id"] for f in m.list_facts(include_inactive=True)}
        missing = [i for i in old_ids if i not in known]
        if missing:
            raise SkillError(f"no memory with id {missing}")
        new_id = m.supersede_facts(old_ids, new_fact, source="explicit")
        return f"Updated: replaced {', '.join(f'#{i}' for i in old_ids)} with #{new_id} \"{new_fact}\"."
