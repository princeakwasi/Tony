"""Picking the right tools for a message by MEANING, not by matching words.

Tony has ~190 tools; the main model is only shown a handful per message (more makes the free models slower and less
accurate). The word/embedding picker chooses that handful, and when it misses, the model truly doesn't see the tool and
says "I can't" or does something else. This step asks a fast model to read the user's message together with a one-line
list of EVERY tool and name the ones the request needs. Its picks are only ever ADDED to the usual selection, so it can
never take a tool away; if it fails or is slow, the turn carries on exactly as before.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

MAX_PICKS = 6
# Greetings, thanks, yes/no: nothing to pick for, so no extra call.
SMALL_TALK = re.compile(r"^\W*(hi|hello|hey|thanks?( you)?|thank you|ok(ay)?|yes|no|yeah|nope|good (morning|night|"
                        r"evening|afternoon)|how are you|cool|great|nice|bye)\b[\W\w]{0,20}$", re.I)

PROMPT = ("You choose tools for an assistant called Tony that controls the user's Windows laptop, browser, blog, "
          "email, files and phone. Read the user's request and pick the tools Tony needs to do EXACTLY what was asked, "
          "in order (at most {n}). Pick a tool only if the request needs it. If it's just conversation, pick none.\n"
          "Reply with JSON only: {{\"tools\": [\"name\", ...]}}\n\nTOOLS:\n{catalogue}")


def catalogue(registry) -> str:
    """One line per tool: name and the first sentence of its description (cached on the registry)."""
    key = len(registry.skills)
    cached = getattr(registry, "_picker_catalogue", None)
    if cached and cached[0] == key:
        return cached[1]
    lines = []
    for s in registry.skills.values():
        first = re.split(r"(?<=[.!?])\s", (s.description or "").strip(), maxsplit=1)[0]
        lines.append(f"{s.name}: {first[:110]}")
    text = "\n".join(lines)
    registry._picker_catalogue = (key, text)
    return text


def worth_picking(user_text: str) -> bool:
    t = (user_text or "").strip()
    return len(t) >= 8 and not SMALL_TALK.match(t)


def parse_picks(content: str, known: set[str]) -> list[str]:
    """Names from the model's reply that are real tools (tolerates prose or code fences around the JSON)."""
    names: list = []
    m = re.search(r"\{.*\}", content or "", re.S)
    if m:
        try:
            names = list((json.loads(m.group(0)) or {}).get("tools") or [])
        except (ValueError, AttributeError):
            names = []
    if not names:
        names = re.findall(r"\b[a-z][a-z0-9_]{2,}\b", content or "")
    out = []
    for n in names:
        n = str(n).strip()
        if n in known and n not in out:
            out.append(n)
    return out[:MAX_PICKS]


def pick(router, registry, user_text: str, recent: str = "", role: str = "utility") -> list[str]:
    """-> tool names the request needs ([] on any failure). `recent` = the last thing said, for follow-ups."""
    if not worth_picking(user_text) or not (getattr(router, "chains", {}) or {}).get(role):
        return []
    ask = (f"Earlier in the conversation: {recent[:400]}\n\n" if recent else "") + f"User's request: {user_text[:1500]}"
    try:
        msg = router.chat(role, [{"role": "system", "content": PROMPT.format(n=MAX_PICKS, catalogue=catalogue(registry))},
                                 {"role": "user", "content": ask}],
                          json_mode=True, temperature=0, max_wait=8, skip_local=True)
    except Exception as e:
        log.info("tool picker skipped: %s", e)
        return []
    return parse_picks(getattr(msg, "content", "") or "", set(registry.skills))
