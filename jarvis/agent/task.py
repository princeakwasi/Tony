"""The ACTIVE TASK: what the user last told Tony to do, kept (across restarts) so that a follow-up such as 'continue',
'try again', 'make it bigger' or 'that isn't what I wanted' carries on with or corrects THAT task, instead of being
read as a fresh, context-free request."""
from __future__ import annotations

import json
import re
import time

KEY = "task:active"
MAX_AGE = 6 * 3600           # even an explicit 'continue' / 'try again' reaches back at most this far (not overnight)
INFER_AGE = 2 * 3600         # a follow-up recognised only by meaning, or a vague 'go ahead', must be this recent

_LEAD = r"^\W*(?:ok(?:ay)?[,. ]+|yes[,. ]+|please[,. ]+|tony[,. ]+|now[,. ]+)*"
_TAIL = r"\b[\w ,]{0,25}[.!]*\s*$"
# unmistakably about the last task
FOLLOW = re.compile(_LEAD + r"(continue|carry on|keep going|resume|finish (it|that|the rest)|do it again|try( it)? again|"
                    r"retry|redo( it)?|once more|one more time|do the rest)" + _TAIL, re.I)
# could just as well answer whatever Tony said last ('Shall I fix them?' -> 'go ahead')
VAGUE = re.compile(_LEAD + r"(go on|go ahead|proceed|do it|again|the rest)" + _TAIL, re.I)
# unmistakable complaints about what Tony just did
CORRECT = re.compile(r"\b(that(?:'s| is|’s)? not what i (asked|wanted|said|meant|told)|that isn(?:'|’)?t what i (asked|wanted|"
                     r"said|meant|told)|not what i (asked|wanted|told you)|you did(?:n(?:'|’)?t| not) (do|follow|listen)|"
                     r"(that(?:'s| is|’s)|you opened|you clicked|you sent|you did) (the )?wrong (page|thing|one|file|tab|"
                     r"window|screen|post|folder|app)|i did(?:n(?:'|’)?t| not) (ask|tell|say) (you|for)|do what i (said|told|"
                     r"asked)|follow my instructions?|listen to (me|what i))", re.I)
# a correction only at the START of the message ('No, I said the drafts page'); 'I said hi to mum' in the middle of a
# sentence about something else is not one
CORRECT_START = re.compile(r"^\W*(no|nope|not that|wrong)?[,.!\s]*(tony[,. ]+)?i (said|told you|asked( you)?( for)?|meant)\b",
                           re.I)
QUESTION = re.compile(r"^\W*(what|who|when|where|why|how|which|is|are|was|were|do|does|did|can you tell|tell me (what|"
                      r"who|when|where|why|how|about))\b|\?\s*$", re.I)


def load(memory) -> dict | None:
    try:
        t = json.loads(memory.kv_get(KEY, "") or "null")
    except (ValueError, AttributeError):
        return None
    if not isinstance(t, dict) or not t.get("asked") or time.time() - float(t.get("at", 0)) > MAX_AGE:
        return None
    return t


def save(memory, task: dict) -> None:
    try:
        memory.kv_set(KEY, json.dumps(task, ensure_ascii=False))
    except Exception:
        pass


def is_question(text: str) -> bool:
    return bool(QUESTION.search(text or ""))


def relation(user_text: str, active: dict | None, inferred: str = "new", last_said: str | None = None) -> str:
    """-> 'new' | 'continue' | 'correct': is this message its own task, or about the active one?
    `last_said` = Tony's last message before this one: if it isn't the task's own reply (a morning brief, a repair
    report, a question about something else came since), a vague 'go ahead' answers THAT, not the old task."""
    if not active:
        return "new"
    t = (user_text or "").strip()
    recent = time.time() - float(active.get("at", 0)) <= INFER_AGE
    reply = (active.get("reply") or "")[:80]
    others_since = bool(reply) and last_said is not None and not (last_said or "").strip().startswith(reply.strip())
    if FOLLOW.match(t):
        return "continue"
    if VAGUE.match(t):
        return "continue" if recent and not others_since else "new"
    if CORRECT.search(t):
        return "correct"
    m = CORRECT_START.match(t)
    if m and recent and (m.group(1) or inferred == "correct"):   # 'No, I said…'; a bare 'I said…' needs the model to agree
        return "correct"
    if inferred in ("continue", "correct") and recent:
        return inferred
    return "new"


def should_track(new_rule: str, steps: list, relation: str, used: list, user_text: str) -> bool:
    """Whether this turn becomes (or updates) the active task. A turn that only sets a standing rule — 'from now on,
    never close any window' — is NOT something to 'try again' or correct later, so it must never become the active
    task (otherwise a following 'try again'/'that's wrong' reaches back to the rule instead of the real task). Any
    turn with actual steps, or that continues/corrects the existing task, or that used a tool on a non-question, is
    tracked as before."""
    if new_rule and not steps and relation == "new":
        return False
    return bool(steps) or relation != "new" or (bool(used) and not is_question(user_text))


def full_text(active: dict, user_text: str) -> str:
    """The whole instruction so far: what they first asked, what they added, and what they say now."""
    said = [s for s in active.get("said", []) if s]
    return (active["asked"] + "".join(f"\nThen they said: {s}" for s in said) + f"\nNow they say: {user_text}")


def describe(active: dict) -> str:
    out = f"“{active['asked'][:500]}”"
    if active.get("steps"):
        out += " Steps: " + "; ".join(active["steps"])
    return out


def block(active: dict, rel: str) -> str:
    """For the prompt, when this message is about the active task."""
    out = ("\n\nACTIVE TASK (given earlier; it is still the objective, don't ask them to repeat it): “"
           + active["asked"][:800] + "”")
    for s in active.get("said", [])[-3:]:
        out += f"\nThen they said: “{s[:300]}”"
    if active.get("steps"):
        out += "\nIts steps: " + " | ".join(f"{i}. {t}" for i, t in enumerate(active["steps"], 1))
    if active.get("missing"):
        out += "\nNot done last time: " + "; ".join(active["missing"])
    if rel == "correct":
        out += ("\nTheir new message says it was done WRONG. Don't defend it and don't start something else: do that "
                "same task again the way they asked, fixing exactly what they point out now. Their words now win "
                "where they differ.")
    else:
        out += ("\nTheir new message continues this task: carry on from where it stopped (do what's still missing, or "
                "apply what they add now). Don't start a different task and don't redo what already succeeded.")
    return out


def record(active: dict | None, rel: str, user_text: str, steps: list[str], dont: list[str], verdict: dict | None,
           tools: list[str], reply: str = "") -> dict:
    cont = rel != "new" and bool(active)
    return {"asked": active["asked"] if cont else user_text[:1500],
            "said": ((active.get("said", []) + [user_text[:400]])[-4:] if cont else []),
            "steps": steps[:5], "dont": dont[:3],
            "verdict": (verdict or {}).get("verdict", ""), "missing": (verdict or {}).get("missing", [])[:5],
            "tools": list(dict.fromkeys(tools))[:8], "at": time.time(),
            "reply": " ".join((reply or "").split())[:160]}     # Tony's answer: was it the last thing he said?
