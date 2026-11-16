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

PROMPT = ("You prepare a request for an assistant called Tony that controls the user's Windows laptop, browser, blog, "
          "email, files and phone. Read the user's request and answer with JSON only:\n"
          "{{\"tools\": [up to {n} tool names Tony needs to do EXACTLY what was asked, in order; none for conversation],\n"
          " \"steps\": [the separate things the user told Tony to do, in their order, each a short phrase in the user's "
          "OWN words (1 to 5). Add nothing they didn't ask. Empty for a question or conversation],\n"
          " \"dont\": [things the user said NOT to do, in their own words; usually empty],\n"
          " \"relates\": \"new\" | \"continue\" | \"correct\"  (only when an ACTIVE TASK is shown: does this message "
          "start a new task, carry on with or add to the active task, or say the active task was done wrong? Otherwise "
          "\"new\"),\n"
          " \"rule\": \"a standing instruction for ALL future requests, if the user gives one now ('from now on...', "
          "'always...', 'never...'), in their own words; otherwise empty\",\n"
          " \"meaning\": {{\"phrase\": \"a word or phrase of theirs\", \"means\": \"what they say it means\"}} ONLY if "
          "the user explains in this message what one of their own phrases means; otherwise {{}},\n"
          " \"unclear\": {{\"question\": \"one short question\", \"options\": [\"reading A\", \"reading B\"]}} ONLY if "
          "the request is something to DO, could mean two clearly DIFFERENT actions, and doing the wrong one would "
          "waste real work or change the wrong thing. Never for questions or chat, never when one reading is the "
          "usual one, never to ask permission. Almost always {{}}}}\n\nTOOLS:\n{catalogue}")

STOP = set("a an the to of in on at for and or my me you your it is are be do please tony sir then also with that this "
           "i so can could would will just now from into up out all any some".split())


def _content(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in STOP and len(w) > 1}


def own_words(items, source: str, limit: int = 5) -> list[str]:
    """Keep only steps made of the user's OWN words (most of each step's words appear in what they wrote). A step
    the model invented or reworded into something else is dropped, so the brief can never add to the instruction."""
    src, out = _content(source), []
    for it in items if isinstance(items, list) else []:
        t = " ".join(str(it).split())[:200]
        w = _content(t)
        if t and w and len(w & src) / len(w) >= 0.6 and t not in out:
            out.append(t)
    return out[:limit]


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
    parsed = False
    m = re.search(r"\{.*\}", content or "", re.S)
    if m:
        try:
            names = list((json.loads(m.group(0)) or {}).get("tools") or [])
            parsed = True
        except (ValueError, AttributeError, TypeError):
            names = []
    if not parsed:                                       # prose instead of JSON: any real tool names in it
        names = re.findall(r"\b[a-z][a-z0-9_]{2,}\b", content or "")
    out = []
    for n in names:
        n = str(n).strip()
        if n in known and n not in out:
            out.append(n)
    return out[:MAX_PICKS]


EMPTY = {"tools": [], "steps": [], "dont": [], "relates": "", "rule": "", "meaning": {}, "unclear": {}}


def clear_question(u) -> dict:
    """A usable clarifying question: one question, two or three short, different readings. Else {}."""
    if not isinstance(u, dict):
        return {}
    q = " ".join(str(u.get("question") or "").split())[:200]
    opts = []
    for o in (u.get("options") or []) if isinstance(u.get("options"), list) else []:
        o = " ".join(str(o).split())[:80]
        if o and o.lower() not in [x.lower() for x in opts]:
            opts.append(o)
    if not q or not 2 <= len(opts) <= 3:
        return {}
    return {"question": q if q.endswith("?") else q + "?", "options": opts}


def _role(router, role: str) -> str:
    """The `check` models when they're set up (their own free allowance), else the role asked for."""
    chains = getattr(router, "chains", {}) or {}
    return "check" if role == "utility" and chains.get("check") else role


def understand(router, registry, user_text: str, recent: str = "", role: str = "utility", active: str = "",
               words: dict | None = None) -> dict:
    """-> {"tools", "steps", "dont", "relates", "rule"} (the EMPTY values on any failure). `recent` = the last thing
    said, for follow-ups like 'now send it'; `active` = the task Tony was last given, in words."""
    role = _role(router, role)
    if not worth_picking(user_text) or not (getattr(router, "chains", {}) or {}).get(role):
        return dict(EMPTY)
    ask = (("What the user means by their own words: " + "; ".join(f"“{p}” = {m}" for p, m in words.items())[:600]
            + "\n\n" if words else "")
           + (f"ACTIVE TASK (given earlier): {active[:900]}\n\n" if active else "")
           + (f"Earlier in the conversation: {recent[:400]}\n\n" if recent else "") + f"User's request: {user_text[:1500]}")
    try:
        msg = router.chat(role, [{"role": "system", "content": PROMPT.format(n=MAX_PICKS, catalogue=catalogue(registry))},
                                 {"role": "user", "content": ask}],
                          json_mode=True, temperature=0, max_wait=8, skip_local=True)
    except Exception as e:
        log.info("tool picker skipped: %s", e)
        return dict(EMPTY)
    content = getattr(msg, "content", "") or ""
    d: dict = {}
    m = re.search(r"\{.*\}", content, re.S)
    if m:
        try:
            d = json.loads(m.group(0)) or {}
        except ValueError:
            d = {}
    if not isinstance(d, dict):
        d = {}
    source = user_text + " " + active                    # a follow-up's steps may use the active task's words
    rel = str(d.get("relates") or "new").lower()
    return {"tools": parse_picks(content, set(registry.skills)),
            "steps": own_words(d.get("steps"), source), "dont": own_words(d.get("dont"), source, 3),
            "relates": (rel if rel in ("continue", "correct") else "new") if active else "",
            "rule": " ".join(str(d.get("rule") or "").split())[:300],
            "meaning": d.get("meaning") if isinstance(d.get("meaning"), dict) else {},
            "unclear": clear_question(d.get("unclear"))}


def pick(router, registry, user_text: str, recent: str = "", role: str = "utility") -> list[str]:
    """-> tool names the request needs ([] on any failure)."""
    return understand(router, registry, user_text, recent, role)["tools"]


def brief(steps: list[str], dont: list[str]) -> str:
    """The instruction as a checklist, added to Tony's prompt for this one request."""
    if not steps and not dont:
        return ""
    out = "\n\nTHIS REQUEST, in the user's own words (their message is the authority):"
    if steps:
        out += "\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(steps, 1))
        out += ("\nDo exactly these, in this order, with tools. Nothing else: no other page, file, post or action they "
                "didn't ask for, and never something similar in place of what they asked. If a step can't be done, say "
                "which one and the tool's exact reason; don't swap it for another thing.")
    if dont:
        out += "\nThey said NOT to: " + "; ".join(dont) + "."
    return out


CHECK = """You check an assistant's work against what its user told it to do. Be strict but fair.

THE USER SAID: {asked}
{steps}{rules}
WHAT THE ASSISTANT DID (tool calls and their results, in order):
{did}

ITS REPLY TO THE USER: {reply}

Answer with JSON only:
{{"verdict": "done" | "missing" | "different" | "blocked",
  "missing": ["each thing the user asked for that was NOT done, in the user's words"],
  "extra": ["each action taken that the user did not ask for"]}}
- "done": every part was done (or it was only a question, and it was answered).
- "missing": a part was skipped, or the reply claims it without a tool result showing it.
- "different": the assistant did something else than what was asked (wrong page, wrong file, wrong thing), or
  broke one of the user's standing rules.
- "blocked": it tried the right thing, a tool failed, and the reply says so honestly.
Looking something up before acting is not "extra". Judge only from the tool results above."""


def check(router, asked: str, steps: list[str], did: list[tuple[str, str, str]], reply: str,
          role: str = "utility", rules: list[str] | None = None) -> dict:
    """An independent look at the finished work. -> {"verdict", "missing", "extra"}; 'done' on any failure (a broken
    checker must never hold up or redo a request)."""
    ok = {"verdict": "done", "missing": [], "extra": []}
    role = _role(router, role)
    if not (getattr(router, "chains", {}) or {}).get(role):
        return ok
    log_text = "\n".join(f"- {n}({a[:200]}) -> {r[:300]}" for n, a, r in did[-12:]) or "(no tools were used)"
    step_text = ("AS STEPS:\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(steps, 1)) + "\n") if steps else ""
    rule_text = ("THE USER'S STANDING RULES:\n" + "\n".join(f"- {r}" for r in rules[:12]) + "\n") if rules else ""
    try:
        msg = router.chat(role, [{"role": "user", "content": CHECK.format(asked=asked[:2000], steps=step_text,
                                                                          rules=rule_text, did=log_text,
                                                                          reply=(reply or "")[:1200])}],
                          json_mode=True, temperature=0, max_wait=8, skip_local=True)
        m = re.search(r"\{.*\}", getattr(msg, "content", "") or "", re.S)
        d = json.loads(m.group(0)) if m else {}
    except Exception as e:
        log.info("obedience check skipped: %s", e)
        return ok
    if not isinstance(d, dict) or d.get("verdict") not in ("done", "missing", "different", "blocked"):
        return ok
    lst = lambda v: [" ".join(str(x).split())[:200] for x in v if str(x).strip()][:5] if isinstance(v, list) else []
    return {"verdict": d["verdict"], "missing": lst(d.get("missing")), "extra": lst(d.get("extra"))}
