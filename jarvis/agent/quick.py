"""The quick lane (how the user's Jarvis answers so fast): a short, plain QUESTION gets one model call.

Tony normally spends two extra model calls on every request: a fast model reads his whole tool list first (the tool
picker), and a second model checks the finished reply against the instructions before it is sent. For an instruction
("click Stats and send me a screenshot") both earn their time. For a plain question ("is my firewall on?", "what's the
time in London?") they mostly add waiting, often 10-20 s on the free models, before an answer that one call gives.

So a message that is short, is a question (or small talk), asks for no action, sets no standing rule and doesn't follow
up the current task goes straight to the main model with the word-matched tools. Nothing else is lost: a reply that
says "I can't" with no tool used is still retried with many more tools (the loop's own nudge), so a question that does
need a tool the word match missed still gets it. Any doubt means the full path, exactly as before."""
from __future__ import annotations

import re

QUICK_WORDS = 25           # longer messages are usually instructions or several things at once: the full path

QUESTION = re.compile(
    r"^\W*(what|what's|whats|who|who's|whose|whom|when|where|which|why|how|is|isn't|are|aren't|was|were|am|do|does|"
    r"did|can|could|would|will|should|have|has|had|tell me|explain|define|meaning of|any)\b", re.I)
SMALL_TALK = re.compile(r"^\W*(hi|hello|hey|good (morning|afternoon|evening|night)|thanks?( you)?|thank you|ok(ay)?|"
                        r"cool|nice|great)\b[\w\s,!.]*$", re.I)
# asks Tony to DO something: the full path (picker + instruction check), even when phrased as a question
ACTION = re.compile(
    r"\b(send|post|publish|share|delete|remove|close|open|click|tap|press|type|write|create|make|build|install|"
    r"uninstall|download|upload|play|pause|stop|email|e-mail|mail|message|text|whatsapp|call|ring|remind|schedule|"
    r"book|buy|pay|order|transfer|move|copy|rename|save|edit|change|update|set|turn|switch|start|restart|run|fix|"
    r"repair|draft|reply|forward|screenshot|record|print|go to|navigate|log ?in|sign ?in|tweet|translate|summari[sz]e|"
    r"convert|generate|learn|study|remember|forget|cancel|clean|organi[sz]e|backup|back up|check (my|the|on|if|for))\b",
    re.I)
SEVERAL = re.compile(r"\b(and then|after that|then also|as well|also|plus)\b|;|\?.+\?", re.I)
# points back at what Tony was just doing ("did it work?", "again?"): while a task is in progress, the picker is what
# recognises such a follow-up by its meaning, so these keep the full path then
REFERS_BACK = re.compile(r"\b(it|that|this|these|those|them|there|done|finished|work(ed|ing|s)?|again|same|yet|"
                         r"still|so far)\b", re.I)
# asks about something that changes (news, prices, scores, who holds an office, today's numbers): never answered from
# the model's memory, which is months old. Like Jarvis's "grounded" requests: a tool looks it up first.
FRESH = re.compile(
    r"\b(today|today's|tonight|yesterday|tomorrow|this (week|weekend|month|year|morning|evening)|last (night|week|"
    r"month)|right now|now|currently|current|latest|recent(ly)?|newest|breaking|news|headlines?|live|scores?|won|"
    r"winners?|results?|price|prices|cost|rates?|exchange|dollar|cedi|stocks?|shares|bitcoin|crypto|weather|forecast|"
    r"rain|temperature|president|prime minister|minister|governor|ceo|mayor|king|election|trending|happening|"
    r"released|update|still alive|open now)\b", re.I)
# the date and time come with every request, so these need no lookup
OWN_CLOCK = re.compile(r"^\W*(what('s| is)? (the )?(time|date|day)( is it)?( now| today)?|what day is (it|today)|"
                       r"(what is )?today's date|what time is it( now)?)\W*$", re.I)
ADDRESS = re.compile(r"https?://|www\.|\b[\w-]+\.(com|org|net|io|gh|co|uk|de|edu|gov|app|ai)\b|@\w", re.I)


def fresh(user_text: str) -> bool:
    """Asks about something current, so a tool must look it up (web_search, or the user's own tool for it)."""
    t = " ".join((user_text or "").split())
    if not t or not FRESH.search(t) or OWN_CLOCK.match(t) or ACTION.search(t):
        return False                           # (an instruction or a statement: not asking to be told a fact)
    try:
        from jarvis import rules
        if rules.CUE.search(t):                # "from now on…"
            return False
    except Exception:
        pass
    return bool(QUESTION.match(t) or t.endswith("?") or re.match(r"^\W*(latest|any) (news|update)", t, re.I))


def is_quick(user_text: str, task_in_progress: bool = False) -> bool:
    """A short plain question or small talk: one model call is enough (see the module note). `task_in_progress`: Tony
    was given a task recently, so a question pointing back at it ("is it done?") isn't a fresh question."""
    t = " ".join((user_text or "").split())
    if not t or len(t.split()) > QUICK_WORDS:
        return False
    if task_in_progress and REFERS_BACK.search(t):
        return False
    if ACTION.search(t) or SEVERAL.search(t) or ADDRESS.search(t) or fresh(t):
        return False                           # (a current fact: the full path, and it must be looked up)
    try:
        from jarvis import rules
        if rules.CUE.search(t):                    # "from now on…", "always…": a standing rule, not a question
            return False
    except Exception:
        return False
    return bool(QUESTION.match(t) or t.endswith("?") or SMALL_TALK.match(t))
