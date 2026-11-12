"""One-time repairs of memory that earlier versions polluted."""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

SHIFTY = re.compile(r"\b(shifts?|rota|roster|dienstplan|kitchen|service|scheduled to work|work(s|ing)? (on|from)|"
                    r"work days?|days? (you|i|they) work)\b", re.I)
TIME = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*day\b", re.I)


def purge_invented_shifts(memory) -> int:
    """Shifts Tony once listed without reading them got auto-saved as the user's facts/calendar, so he kept repeating
    them. Remove auto-saved shift items, auto facts about work days/times, and shift lines in old summaries.
    Things the user saved on purpose (source 'manual') are kept. Runs once."""
    if memory.kv_get("cleanup:invented-shifts-v1", ""):
        return 0
    n = 0
    try:
        for f in memory.list_facts():
            if (f.get("source") or "auto") == "auto" and SHIFTY.search(f["text"]) and TIME.search(f["text"]):
                n += memory.delete_fact(f["id"])
        from jarvis.memory.schedule import schedule
        st = schedule(memory)
        for it in st.items():
            if it.get("source") == "auto" and (it.get("kind") == "shift" or SHIFTY.search(it.get("title", ""))):
                n += st.delete(it["id"])
        with memory.lock:
            rows = memory.db.execute("SELECT id, summary FROM sessions WHERE summary != ''").fetchall()
        for sid, summary in rows:
            kept = [s for s in re.split(r"(?<=[.!?])\s+|\n", summary) if not (SHIFTY.search(s) and TIME.search(s))]
            new = " ".join(x for x in kept if x.strip())
            if new != summary:
                memory.set_summary(sid, new)
                n += 1
    except Exception:
        log.exception("shift cleanup failed")
        return n
    memory.kv_set("cleanup:invented-shifts-v1", "done")
    if n:
        log.info("removed %d auto-saved shift entries Tony had made up", n)
    return n
