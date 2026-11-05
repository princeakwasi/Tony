from __future__ import annotations

from .base import Skill


class Remember(Skill):
    name = "remember"
    description = "Store a lasting fact about the user (preference, name, project, goal) when they explicitly ask you to remember something."
    parameters = {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}

    def run(self, fact: str) -> str:
        fid, created = self.ctx.memory.upsert_fact(fact, source="explicit")
        return f"{'Remembered' if created else 'Updated memory'} (fact #{fid})."


class Recall(Skill):
    name = "recall"
    keywords = "remember discussed talked last week before previously"
    description = "Search long-term memory and past conversations, e.g. 'what did we discuss about X', 'what do you know about me'."
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}

    def run(self, query: str) -> str:
        m = self.ctx.memory
        facts = m.relevant_facts(query, k=8)
        msgs = m.search_messages(query, limit=8)
        parts = []
        if facts:
            parts.append("Known facts:\n" + "\n".join(f"- {f['text']}" for f in facts))
        if msgs:
            parts.append("Past conversation excerpts:\n" + "\n".join(f"[{x['ts'][:16]}] {x['role']}: {x['content'][:300]}" for x in msgs))
        return "\n\n".join(parts) or "Nothing found in memory."
