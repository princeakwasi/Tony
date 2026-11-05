"""Background fact extraction and rolling summarisation, run on the cheap `utility` model."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

log = logging.getLogger(__name__)

EXTRACT_PROMPT = """You maintain long-term memory for a personal assistant.
From the exchange below, extract durable facts about the USER worth remembering for future conversations:
preferences, personal details, ongoing projects, goals, relationships, decisions, recurring needs.
Do NOT extract: one-off questions, general world knowledge, things the assistant said, temporary states.
Write each fact as a short standalone sentence starting with "User" (e.g. "User prefers Python over JavaScript.").
Return JSON: {"facts": ["...", ...]}  -- return {"facts": []} if nothing qualifies (this is the common case).

USER: {user}
ASSISTANT: {assistant}"""

SUMMARY_PROMPT = """Update the running summary of this conversation. Keep names, decisions, open tasks and
key facts; drop small talk. Max 150 words.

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


def extract_facts(router, user: str, assistant: str) -> list[str]:
    prompt = EXTRACT_PROMPT.replace("{user}", user[:2000]).replace("{assistant}", assistant[:2000])
    try:
        msg = router.chat("utility", [{"role": "user", "content": prompt}], temperature=0.0, json_mode=True)
    except Exception as e:
        log.warning("fact extraction failed: %s", e)
        return []
    data = parse_json_object(msg.content) or {}
    facts = data.get("facts", [])
    return [f.strip() for f in facts if isinstance(f, str) and 8 <= len(f.strip()) <= 300][:5]


def summarise(router, summary: str, turns: list[dict[str, Any]]) -> str:
    rendered = "\n".join(f"{t['role']}: {t.get('content') or ''}"[:800] for t in turns)
    prompt = SUMMARY_PROMPT.replace("{summary}", summary or "(none)").replace("{turns}", rendered)
    try:
        return router.chat("utility", [{"role": "user", "content": prompt}], temperature=0.0).content.strip()
    except Exception as e:
        log.warning("summarisation failed: %s", e)
        return summary
