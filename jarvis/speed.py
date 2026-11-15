"""'Why are you so slow?': an honest answer from Tony's own measurements of his recent replies (where the time went:
the AI, waiting for busy free models, falling back to slower ones, the tools themselves) and what would help."""
from __future__ import annotations

import json
import statistics

KEY = "perf:recent"
KEEP = 40


import threading as _threading

_LOCK = _threading.Lock()         # several tasks can finish at once: one read-change-write at a time


def save_timing(memory, t: dict) -> None:
    with _LOCK:
        _save_timing(memory, t)


def _save_timing(memory, t: dict) -> None:
    try:
        rows = json.loads(memory.kv_get(KEY, "[]") or "[]")
    except ValueError:
        rows = []
    rows = (rows + [t])[-KEEP:]
    memory.kv_set(KEY, json.dumps(rows))


def recent(memory) -> list[dict]:
    try:
        return json.loads(memory.kv_get(KEY, "[]") or "[]")
    except (ValueError, AttributeError):
        return []


def report(rows: list[dict]) -> str:
    rows = [r for r in rows if r.get("total") is not None and r.get("llm_calls")]
    if not rows:
        return ("I haven't timed any replies yet (it starts with this version). Ask me a few things, then ask again "
                "and I'll tell you exactly where the time goes.")
    totals = [r["total"] for r in rows]
    n = len(rows)
    med = statistics.median(totals)
    llm = sum(r.get("llm", 0) for r in rows)
    tools = sum(r.get("tools", 0) for r in rows)
    waited = sum(r.get("waited", 0) for r in rows)
    fails = sum(r.get("failovers", 0) for r in rows)
    calls = sum(r.get("llm_calls", 0) for r in rows)
    models: dict[str, int] = {}
    for r in rows:
        if r.get("model"):
            models[r["model"]] = models.get(r["model"], 0) + 1
    local = sum(c for m, c in models.items() if m.startswith("ollama"))
    slow = max(rows, key=lambda r: r["total"])
    lines = [f"My last {n} replies took {med:.0f} seconds each in the middle (fastest {min(totals):.0f}s, slowest "
             f"{max(totals):.0f}s). Of all that time: the AI models {llm / max(sum(totals), 0.1):.0%}, my tools "
             f"{tools / max(sum(totals), 0.1):.0%}" + (f", and {waited:.0f}s waiting for busy free models" if waited
                                                       else "") + "."]
    lines.append("Who answered: " + ", ".join(f"{m} ({c})" for m, c in sorted(models.items(), key=lambda kv: -kv[1])))
    lines.append(f"Slowest ({slow['total']:.0f}s at {slow.get('at', '?')}): {slow.get('llm_calls', 0)} AI call(s), "
                 f"{slow.get('llm', 0):.0f}s in the AI, {slow.get('tools', 0):.0f}s in tools "
                 f"({', '.join(slow.get('tool_names') or []) or 'none'})"
                 + (f", {slow['waited']:.0f}s waiting" if slow.get("waited") else "") + ".")
    why = []
    if waited > 10 or fails > n // 2:
        why.append(f"the free AI models were often busy or out of today's allowance ({fails} time(s) one failed and "
                   "the next had to answer). Free Mistral and NVIDIA keys give me fast backups (I can tell you how to "
                   "get them)")
    if local:
        why.append(f"{local} answer(s) came from the small offline model on this laptop, which is slow on this "
                   "processor: that happens when every online model is out")
    if calls / n > 3:
        why.append(f"tasks took {calls / n:.1f} AI calls on average (each tool step is another call)")
    if tools > llm:
        names: dict[str, float] = {}
        for r in rows:
            for t in r.get("tool_names") or []:
                names[t] = names.get(t, 0) + r.get("tools", 0) / max(len(r.get("tool_names") or [1]), 1)
        top = sorted(names.items(), key=lambda kv: -kv[1])[:3]
        why.append("most time went into the tools themselves: " + ", ".join(f"{t} ({s:.0f}s)" for t, s in top)
                   + " (web pages and builds take a while to load)")
    if not why:
        why.append("nothing stands out: this is about as fast as the free models answer")
    return "\n".join(lines) + "\nMain reasons: " + "; ".join(why) + "."
