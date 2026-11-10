"""Background fact extraction and rolling summarisation, run on the cheap `utility` model."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

log = logging.getLogger(__name__)

EXTRACT_PROMPT = """You maintain long-term memory for a personal assistant. Today is {today}.
From the exchange below extract three things. Most of the time all three lists are empty.

1. "facts": durable facts about the USER (preferences, personal details, projects, goals, relationships, decisions).
   Short standalone sentences starting with "User". Not one-off questions, world knowledge or temporary states.
2. "schedule": commitments with a date that the USER states as their own (deadlines, exams, interviews, appointments,
   classes, shifts, trips). Each: {"title": "...", "kind": "deadline|exam|class|meeting|appointment|event|shift|other",
   "when": "YYYY-MM-DD HH:MM" (or "YYYY-MM-DD" if no time given; resolve words like 'Friday' using today's date),
   "recurrence": "none|daily|weekdays|weekly|monthly"}. Only if the user clearly said it; never guess a date.
3. "followups": caring check-in questions to ask AFTER an upcoming event the user mentioned (interview, exam,
   doctor visit, trip, presentation). Each: {"question": "How did the interview at Acme go?", "when": "YYYY-MM-DD HH:MM"}
   timed for after the event.

Return JSON only: {"facts": [], "schedule": [], "followups": []}

USER: {user}
ASSISTANT: {assistant}"""

SUMMARY_PROMPT = """Update the running summary of this conversation. Keep names, decisions and key facts; drop
small talk. Max 150 words. End with a line starting "Still open:" listing anything unfinished or promised (by the
user or the assistant) that hasn't been done yet, or "Still open: nothing".

Current summary:
{summary}

New turns:
{turns}

Updated summary:"""


def parse_json_object(text: str) -> dict[str, Any] | None:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None


def extract_memory(router, user: str, assistant: str) -> dict[str, list]:
    import datetime as dt

    today = dt.date.today().strftime("%A %Y-%m-%d")
    prompt = (EXTRACT_PROMPT.replace("{today}", today).replace("{user}", user[:2000]).replace("{assistant}", assistant[:2000]))
    empty = {"facts": [], "schedule": [], "followups": []}
    try:
        msg = router.chat("utility", [{"role": "user", "content": prompt}], temperature=0.0, json_mode=True)
    except Exception as e:
        log.warning("memory extraction failed: %s", e)
        return empty
    data = parse_json_object(msg.content) or {}
    facts = [f.strip() for f in data.get("facts", []) if isinstance(f, str) and 8 <= len(f.strip()) <= 300][:5]
    sched = [s for s in data.get("schedule", []) if isinstance(s, dict) and s.get("title") and s.get("when")][:3]
    fups = [f for f in data.get("followups", []) if isinstance(f, dict) and f.get("question") and f.get("when")][:2]
    return {"facts": facts, "schedule": sched, "followups": fups}


def extract_facts(router, user: str, assistant: str) -> list[str]:
    return extract_memory(router, user, assistant)["facts"]


def summarise(router, summary: str, turns: list[dict[str, Any]]) -> str:
    rendered = "\n".join(f"{t['role']}: {t.get('content') or ''}"[:800] for t in turns)
    prompt = SUMMARY_PROMPT.replace("{summary}", summary or "(none)").replace("{turns}", rendered)
    try:
        return router.chat("utility", [{"role": "user", "content": prompt}], temperature=0.0).content.strip()
    except Exception as e:
        log.warning("summarisation failed: %s", e)
        return summary
