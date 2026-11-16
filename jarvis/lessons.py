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


PROPOSAL = "lessons:proposal"     # a rule Tony offered to make out of a correction given several times
REPEATS = 3                       # corrected this often about the same thing -> offer to make it a standing rule
SELF_KEEP = 25                    # how many lessons of his own (caught mistakes, failed attempts) are kept
# failures that teach nothing about HOW to do a request: they pass by themselves or need the user
PASSING = re.compile(r"timed? ?out|timeout|connection|network|internet|rate.?limit|allowance|busy|reconnect|"
                     r"sign.?in|log.?in|declined|approv|already made this exact call|unknown tool|in use by", re.I)


def add(memory, asked: str, correction: str, tools: list[str], source: str = "user") -> dict | None:
    """Save a lesson. A newer lesson about the same request (or, for the user's corrections, with the same
    correction) replaces the older one and counts up how often it was needed. -> the lesson, or None.
    source: 'user' (they corrected Tony) | 'self' (his own check caught it) | 'how' (a failed attempt, then what worked)"""
    asked, correction = " ".join((asked or "").split())[:400], " ".join((correction or "").split())[:400]
    if memory is None or not asked or not correction or (source == "user" and not says_something(correction)):
        return None
    rows = load(memory)

    def same(r: dict) -> bool:
        if r.get("source", "user") != source:
            return False
        return _similar(r["asked"], asked) >= 0.8 or (source == "user" and _similar(r["correction"], correction) >= 0.7)
    old = [r for r in rows if same(r)]
    count = max([r.get("count", 1) for r in old] or [0]) + 1
    row = {"id": max([r.get("id", 0) for r in rows] or [0]) + 1, "asked": asked, "correction": correction,
           "tools": list(dict.fromkeys(tools))[:6], "at": time.strftime("%d %b %Y"), "t": time.time(), "source": source, "count": count,
           "vec": _vec(memory, asked)}                  # so a differently worded request still finds it
    rows = [r for r in rows if r not in old] + [row]
    mine = [r for r in rows if r.get("source", "user") != "user"]
    for extra in mine[:-SELF_KEEP]:                      # his own lessons never crowd out the user's corrections
        rows.remove(extra)
    _save(memory, rows)
    return row


def from_own_check(memory, asked: str, missing: list[str], tools: list[str]) -> dict | None:
    """His own check sent him back ('you left out X') and the second go really did more: keep that, so the same
    request isn't done half again tomorrow."""
    what = ("You first left out: " + "; ".join(m for m in missing if m)[:300] + ". Do every part the first time."
            if missing else "Your first attempt wasn't what was asked; your own check caught it. Read the request again "
                            "and do exactly that.")
    return add(memory, asked, what, tools, source="self")


def from_failed_attempt(memory, asked: str, calls: list[tuple[str, str, str]]) -> dict | None:
    """In one request a tool call FAILED and a later one WORKED: remember which way works for this kind of request.
    `calls` = [(tool, arguments, result)] in order. Passing troubles (network, sign-in, a declined approval) teach
    nothing and are skipped."""
    from jarvis.diagnostics import redact
    failed = None
    for i, (name, args, result) in enumerate(calls):
        res = str(result)
        if res.startswith("ERROR"):
            if not PASSING.search(res):
                failed = (i, name, args, res)
            continue
        if failed is not None and i > failed[0]:
            _, fname, fargs, fres = failed
            if name == fname and args == fargs:
                failed = None                             # the very same call worked on a second go: nothing to learn
                continue
            how = (f"{fname}({redact(fargs)[:120]}) failed ({redact(fres[6:].strip())[:140]}); what worked: "
                   f"{name}({redact(args)[:120]}). Go straight to what worked.")
            return add(memory, asked, how, [name], source="how")
    return None


def propose_rule(memory, row: dict) -> str:
    """After the same correction was needed REPEATS times: offer to make it a standing rule (a rule is in front of
    Tony on every request; a lesson only when the wording is similar). -> the offer in words ('' if not due)."""
    if row.get("source", "user") != "user" or row.get("count", 1) < REPEATS or row.get("offered"):
        return ""
    rule = f"When I ask “{row['asked'][:110]}”: {row['correction'][:170]}"
    rows = load(memory)
    for r in rows:
        if r.get("id") == row["id"]:
            r["offered"] = True
    _save(memory, rows)
    memory.kv_set(PROPOSAL, json.dumps({"rule": rule, "at": time.time()}, ensure_ascii=False))
    return (f"You've had to correct me about this {row['count']} times. Shall I make it a standing rule, so I see it on "
            f"every request? It would say: “{rule}”. Say “make it a rule”.")


AGREE = re.compile(r"^\W*(yes|yeah|yep|ok(ay)?|sure|please do|do it|go ahead|make (it|that|this) a rule)\b[\w ,.!]{0,30}$", re.I)


def accept_proposal(memory, user_text: str, max_age: float = 1800) -> str:
    """The user answers Tony's offer ('make it a rule' / 'yes'): -> the rule to save ('' if this isn't that)."""
    try:
        p = json.loads(memory.kv_get(PROPOSAL, "") or "null")
    except (ValueError, AttributeError):
        p = None
    if not p or time.time() - float(p.get("at", 0)) > max_age:
        return ""
    if not AGREE.match(user_text or ""):
        if not re.search(r"\brule\b", user_text or "", re.I):
            memory.kv_set(PROPOSAL, "")                  # they moved on: the offer is over
        return ""
    memory.kv_set(PROPOSAL, "")
    return p["rule"]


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
    lines = []
    for r in found:
        src, did = r.get("source", "user"), (f" (what did it right: {', '.join(r['tools'])})" if r.get("tools") else "")
        if src == "self":
            lines.append(f"- “{r['asked'][:200]}”: {r['correction'][:250]}{did}")
        elif src == "how":
            lines.append(f"- “{r['asked'][:200]}”: last time {r['correction'][:300]}")
        else:
            lines.append(f"- When they asked “{r['asked'][:200]}”, you got it wrong and they said: "
                         f"“{r['correction'][:250]}”{did}")
    return ("\n\nLESSONS from requests like this one (the user's corrections, and mistakes you made and caught). Get "
            "it right the FIRST time now, without being told again:\n" + "\n".join(lines))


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
        return "I haven't saved any lessons yet. When you correct me, or I catch a mistake of my own, I keep it for next time."
    yours = [r for r in rows if r.get("source", "user") == "user"]
    mine = [r for r in rows if r.get("source", "user") != "user"]
    out = []
    if yours:
        out.append("What I've learned from your corrections:")
        out += [f"{r['id']}. When you ask “{r['asked'][:120]}”: {r['correction'][:200]}"
                + (f" (needed {r['count']} times)" if r.get("count", 1) > 1 else "") + f" (since {r['at']})" for r in yours]
    if mine:
        out.append("What I've learned from my own mistakes:")
        out += [f"{r['id']}. “{r['asked'][:100]}”: {r['correction'][:220]}" for r in mine[-12:]]
    return "\n".join(out)
