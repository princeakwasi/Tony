"""Lessons from the user's corrections: 'that isn't what I wanted, I said the DRAFTS page'.

A standing rule covers 'always/never'. A lesson covers one kind of request Tony got wrong: what was asked, what the
user then said to put it right, and the tools that did it properly. The next time a SIMILAR request comes, the lesson
is put in front of Tony before he acts (and its tools are offered), so the same mistake isn't made twice and the
user's corrections stick without anyone changing Tony's code.

Lessons are saved by code, not by the model: only after a correction that says something concrete, and only when the
corrected attempt wasn't itself judged wrong. Tony tells the user each time ('Noted for next time…').
"""
from __future__ import annotations

import json
import re
import time

from jarvis.llm.embed import cosine, stems

KEY = "lessons:list"
MAX_LESSONS = 60
MEANING = 0.72                    # how alike two requests must be by meaning (embedding) when their words differ
# words of a correction that carry no content of their own
EMPTY = re.compile(r"\b(that(?:'s| is|’s)?|this|isn(?:'|’)?t|is|not|what|i|you|asked|wanted|said|meant|told|for|to|did(?:n(?:'|’)?t)?|"
                   r"do|it|again|wrong|no|tony|sir|please|the|a|an|me|my|listen|follow|instructions?|properly|right)\b", re.I)


def load(memory) -> list[dict]:
    try:
        return json.loads(memory.kv_get(KEY, "[]") or "[]") if memory is not None else []
    except (ValueError, AttributeError):
        return []


def _save(memory, rows: list[dict]) -> None:
    memory.kv_set(KEY, json.dumps(rows[-MAX_LESSONS:], ensure_ascii=False))


def says_something(correction: str) -> bool:
    """'That isn't what I wanted' alone teaches nothing; 'I said the drafts page' does."""
    left = EMPTY.sub(" ", correction or "")
    return len(re.findall(r"[A-Za-z0-9]{3,}", left)) >= 2


def _similar(a: str, b: str) -> float:
    sa, sb = stems(a), stems(b)
    if len(sa) < 2 or len(sb) < 2:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


def _vec(memory, text: str) -> list[float] | None:
    try:
        v = memory.embedder.embed_one(text)
        return [round(float(x), 4) for x in v] if v else None
    except Exception:
        return None


def add(memory, asked: str, correction: str, tools: list[str]) -> dict | None:
    """Save a lesson (a newer correction of the same request replaces the older one). -> the lesson, or None."""
    asked, correction = " ".join((asked or "").split())[:400], " ".join((correction or "").split())[:400]
    if memory is None or not asked or not says_something(correction):
        return None
    rows = [r for r in load(memory) if _similar(r["asked"], asked) < 0.8]
    row = {"id": max([r.get("id", 0) for r in load(memory)] or [0]) + 1, "asked": asked, "correction": correction,
           "tools": list(dict.fromkeys(tools))[:6], "at": time.strftime("%d %b %Y"),
           "vec": _vec(memory, asked)}                  # so a differently worded request still finds it
    _save(memory, rows + [row])
    return row


def relevant(memory, user_text: str, k: int = 2, threshold: float = 0.6) -> list[dict]:
    """Lessons from requests like this one (most of the shorter text's meaningful words in common)."""
    rows = load(memory)
    qv = _vec(memory, user_text) if any(r.get("vec") for r in rows) else None
    scored = []
    for r in rows:
        words = _similar(r["asked"], user_text)
        if words >= threshold and len(stems(r["asked"]) & stems(user_text)) >= 2:
            scored.append((1.0 + words, r))             # the same words: the surest match
        elif qv and r.get("vec") and len(qv) == len(r["vec"]):
            meaning = cosine(qv, r["vec"])
            if meaning >= MEANING:
                scored.append((meaning, r))
    scored.sort(key=lambda x: (x[0], x[1].get("id", 0)), reverse=True)
    return [r for _, r in scored[:k]]


def block(found: list[dict]) -> str:
    if not found:
        return ""
    lines = [f"- When they asked “{r['asked'][:200]}”, you got it wrong and they said: “{r['correction'][:250]}”"
             + (f" (what did it right: {', '.join(r['tools'])})" if r.get("tools") else "") for r in found]
    return ("\n\nLESSONS from the user's earlier corrections of requests like this one. Do it THEIR way this time, "
            "without being told again:\n" + "\n".join(lines))


def noted(row: dict) -> str:
    return (f"(Noted for next time: when you ask “{row['asked'][:120]}”, I'll do it the way you just told me. "
            f"Say “forget lesson {row['id']}” if that's wrong.)")


def remove(memory, which: str) -> list[dict]:
    w = (which or "").strip().lower().lstrip("#")
    rows = load(memory)
    if w in ("all", "everything"):
        gone = rows
    elif w.isdigit():
        gone = [r for r in rows if str(r.get("id")) == w]
    else:
        want = stems(w)
        gone = [r for r in rows if want and want <= (stems(r["asked"]) | stems(r["correction"]))]
    if gone:
        _save(memory, [r for r in rows if r not in gone])
    return gone


def describe(memory) -> str:
    rows = load(memory)
    if not rows:
        return "I haven't saved any lessons from corrections yet. When you correct me, I keep it for next time."
    return "What I've learned from your corrections:\n" + "\n".join(
        f"{r['id']}. When you ask “{r['asked'][:120]}”: {r['correction'][:200]} (since {r['at']})" for r in rows)
