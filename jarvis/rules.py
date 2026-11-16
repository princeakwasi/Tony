"""The user's STANDING RULES ('from now on…', 'always…', 'never…'): kept in one list and put in front of Tony on
EVERY request.

Before this, such instructions were ordinary memories, shown to the model only when they happened to resemble the
current message, so a rule like 'never close anything' was often simply not in view. Rules are saved in the user's
own words: by Tony's my_rules tool, or automatically when a message gives one (the message must contain a standing
word like 'always' AND a model must have quoted the rule from it, so a passing 'I never got the email' isn't saved).
Older memories that read like rules are shown too, so nothing has to be taught again.
"""
from __future__ import annotations

import json
import re
import time

KEY = "rules:standing"
MAX_RULES = 14
MAX_FROM_MEMORY = 6

CUE = re.compile(r"\b(from now on|always|never|every ?time|whenever|any ?time|each time|going forward|in (the )?future|"
                 r"don'?t ever|do not ever|at all times|as a rule|by default|no matter what|unless i (say|tell))\b", re.I)


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (s or "").lower().replace("’", "'")))


def load(memory) -> list[dict]:
    try:
        return json.loads(memory.kv_get(KEY, "[]") or "[]") if memory is not None else []
    except (ValueError, AttributeError):
        return []


def _save(memory, rows: list[dict]) -> None:
    memory.kv_set(KEY, json.dumps(rows[-MAX_RULES:], ensure_ascii=False))


def add(memory, text: str) -> str:
    """Save a rule (the same rule again just refreshes it). -> the text as saved ('' if empty)."""
    t = " ".join((text or "").split()).strip(" .")[:300]
    if not t or memory is None:
        return ""
    rows, tw = load(memory), _words(t)
    rows = [r for r in rows if len(tw & _words(r["text"])) / max(1, len(tw | _words(r["text"]))) < 0.8]
    rows.append({"id": (max([r.get("id", 0) for r in load(memory)] or [0]) + 1), "text": t,
                 "at": time.strftime("%d %b %Y"), "t": time.time()})
    _save(memory, rows)
    return t


def remove(memory, which: str) -> list[dict]:
    """Remove by number, or by words from the rule. -> the rules removed."""
    w = (which or "").strip().lower()
    rows = load(memory)
    if not w:
        return []
    if re.fullmatch(r"#?\d+", w):
        gone = [r for r in rows if str(r.get("id")) == w.lstrip("#")]
    else:
        want = _words(w) - {"the", "rule", "about", "that", "one", "my"}
        gone = [r for r in rows if want and want <= _words(r["text"])]
    if gone:
        _save(memory, [r for r in rows if r not in gone])
    return gone


def from_memory(memory) -> list[str]:
    """Older memories that read like standing rules ('...always share...', '...never close...')."""
    try:
        facts = memory.list_facts()
    except Exception:
        return []
    out = [f["text"] for f in facts if CUE.search(f.get("text") or "") and len(f["text"]) <= 300]
    return out[-MAX_FROM_MEMORY:]


def lines(memory) -> list[str]:
    own = [r["text"] for r in load(memory)]
    seen = [_words(t) for t in own]
    for t in from_memory(memory):
        tw = _words(t)
        if all(len(tw & s) / max(1, len(tw | s)) < 0.6 for s in seen):
            own.append(t)
            seen.append(tw)
    return own


def block(memory) -> str:
    """For the prompt of every request."""
    ls = lines(memory)
    if not ls:
        return ""
    return ("\n\nTHE USER'S STANDING RULES (they apply to EVERY request, including this one; only the user's newest "
            "message can override one, and only for what it says; if two rules disagree, the LATER one in "
            "this list wins):\n" + "\n".join(f"- {t}" for t in ls))


# 'I never got the email', 'he always calls late', 'you never listen': a remark about someone, not a rule for Tony
REMARK = re.compile(r"\b(i|he|she|they|we|it|you|who|that|which)\s+(?:have |had |would |will |'ve |'d |’ve |’d )?"
                    r"(always|never)\b", re.I)


def capture(memory, user_text: str, quoted: str) -> str:
    """Save a rule the user gave in this message. Needs BOTH a standing word in their message and the rule quoted from
    it in their own words (most of its words are theirs). -> the saved text, or ''."""
    q = " ".join((quoted or "").split())
    if not q or not CUE.search(REMARK.sub(" ", user_text or "")) or user_text.strip().endswith("?"):
        return ""
    qw, uw = _words(q), _words(user_text)
    if len(qw) < 2 or len(qw & uw) / len(qw) < 0.7:
        return ""
    return add(memory, q)


def describe(memory) -> str:
    rows = load(memory)
    older = [t for t in lines(memory) if t not in [r["text"] for r in rows]]
    if not rows and not older:
        return "You haven't given me any standing rules yet. Say 'from now on …' and I'll keep it."
    out = ["Your standing rules (I see these on every request):"] + [f"{r['id']}. {r['text']} (since {r['at']})"
                                                                     for r in rows]
    if older:
        out += ["From what I remembered earlier:"] + [f"- {t}" for t in older]
    return "\n".join(out)
