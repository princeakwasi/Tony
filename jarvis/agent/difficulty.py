"""Is this request hard enough to deserve Tony's strongest model? A quick local check, no AI call (so it costs
nothing and adds no delay). Hard requests go to the `reasoning` model chain; everything else to `chat`."""
from __future__ import annotations

import re

HARD = re.compile(
    r"\b(write|draft|compose|rewrite|essay|article|proposal|cover letter|letter|report|outline|plan|strategy|"
    r"analy[sz]e|analysis|compare|comparison|evaluate|assess|review my|critique|pros and cons|trade-?offs?|"
    r"explain (why|how)|why (does|do|is|are|did)|how (does|do|can|should) .{3,}|step[- ]by[- ]step|"
    r"research|summari[sz]e|break ?down|business|budget|forecast|calculate .{8,}|design|architecture|"
    r"debug|code|script|program|algorithm|function|optimi[sz]e|negotiate|decide|decision|which (is|should) better)\b",
    re.I)
EASY = re.compile(r"^\s*(hi|hello|hey|thanks?|thank you|ok(ay)?|good (morning|afternoon|evening|night)|yes|no|sure|"
                  r"what time|what'?s the time|what'?s the date|remind me|set (a )?reminder|add (a )?task)\b", re.I)


def assess(text: str) -> tuple[bool, str]:
    """-> (hard?, short reason)."""
    t = (text or "").strip()
    words = len(t.split())
    if not t or (words <= 6 and EASY.search(t)):
        return False, "simple"
    if words >= 60:
        return True, "long request"
    if t.count("?") >= 2:
        return True, "several questions"
    m = HARD.search(t)
    if m and words >= 4:
        return True, f"'{m.group(0).strip()[:20]}'"
    return False, "simple"
