"""The weekly 'what I learned' message.

Tony now learns by himself (from corrections, from mistakes his own check catches, from attempts that failed, from
what the user's phrases mean). Something learned wrong would otherwise stay unseen. Once a week he lists what's new,
what keeps going wrong, and which remembered facts are getting old, each with the words to remove or fix it. The
user confirms by doing nothing, or deletes what's wrong.
"""
from __future__ import annotations

import datetime as dt
import time
from collections import Counter

LAST = "review:last"
EVERY_DAYS = 7


def _when(row: dict) -> float:
    if row.get("t"):
        return float(row["t"])
    try:
        return dt.datetime.strptime(str(row.get("at", "")), "%d %b %Y").timestamp()
    except ValueError:
        return 0.0


def build(memory, days: int = EVERY_DAYS, now: float | None = None) -> str:
    """-> the review, or '' when nothing was learned, nothing keeps failing and nothing is getting old."""
    from jarvis import dictionary, lessons, rules
    from jarvis.diagnostics import ERRORS, _rows
    from jarvis.memory.freshness import oldest
    now = now or time.time()
    since = now - days * 86400
    new = lambda rows: [r for r in rows if _when(r) >= since]
    ls = new(lessons.load(memory))
    yours = [r for r in ls if r.get("source", "user") == "user"]
    mine = [r for r in ls if r.get("source", "user") != "user"]
    words = {k: v for k, v in dictionary.load(memory).items() if v.get("means") and float(v.get("t", 0)) >= since}
    new_rules = new(rules.load(memory))
    errs = [e for e in _rows(memory, ERRORS) if float(e.get("ts", 0)) >= since]
    often = [(tool, n) for tool, n in Counter(e["tool"] for e in errs).most_common(4) if n >= 3]
    try:
        old_facts = oldest(memory.list_facts())
    except Exception:
        old_facts = []
    if not (yours or mine or words or new_rules or often or old_facts):
        return ""
    out = [f"🧠 What I learned in the last {days} days. Leave what's right; remove what's wrong:"]
    if yours:
        out.append("\nFrom your corrections:")
        out += [f"  {r['id']}. When you ask “{r['asked'][:90]}”: {r['correction'][:160]}"
                + (f" (needed {r['count']} times)" if r.get("count", 1) > 1 else "") for r in yours]
    if words:
        out.append("\nYour words:")
        out += [f"  “{k}” = {v['means']}" for k, v in words.items()]
    if new_rules:
        out.append("\nNew standing rules:")
        out += [f"  {r['id']}. {r['text'][:200]}" for r in new_rules]
    if mine:
        out.append("\nFrom my own mistakes (I caught these myself):")
        out += [f"  {r['id']}. “{r['asked'][:80]}”: {r['correction'][:200]}" for r in mine[-8:]]
    if often:
        out.append("\nKept going wrong this week:")
        for tool, n in often:
            last = next((e for e in reversed(errs) if e["tool"] == tool), {})
            out.append(f"  {tool} failed {n} times; last: {str(last.get('error', ''))[:140]}")
        out.append("  (Send me “a problem report” file to forward if this bothers you.)")
    if old_facts:
        out.append("\nThings I remember that may be out of date. Still true?")
        out += [f"  {f['id']}. {f['text'][:140]} (noted {f['days']} days ago)" for f in old_facts]
        out.append("  Tell me the new state, or say “forget memory N”.")
    tail = []
    if yours or mine:
        tail.append("“forget lesson N”")
    if words:
        tail.append("“forget what “…” means”")
    if new_rules:
        tail.append("“forget rule N”")
    if tail:
        out.append("\nTo remove something: " + ", ".join(tail) + ".")
    return "\n".join(out)


def due(memory, now: float | None = None) -> bool:
    """A week since the last one? (The first comes three days after Tony starts keeping track.)"""
    now = now or time.time()
    try:
        last = float(memory.kv_get(LAST, "") or 0)
    except (ValueError, AttributeError):
        last = 0.0
    if not last:
        memory.kv_set(LAST, str(now - (EVERY_DAYS - 3) * 86400))
        return False
    return now - last >= EVERY_DAYS * 86400


def weekly(app, say, now: float | None = None) -> bool:
    """The scheduled job: send the review when a week has passed and there is something to say. -> sent?"""
    cfg = (getattr(app, "cfg", {}) or {}).get("review") or {}
    mem = getattr(app, "memory", None)
    if not cfg.get("enabled", True) or mem is None or not due(mem, now):
        return False
    mem.kv_set(LAST, str(now or time.time()))
    text = build(mem, now=now)
    if text:
        say(text)
    return bool(text)
