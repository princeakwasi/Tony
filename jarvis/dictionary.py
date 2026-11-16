"""The user's OWN WORDS: what their phrases mean ('the dashboard' = Blogger's stats page; 'my writing app' = Notepad).

Until now each such phrase was hard-coded into Tony after it went wrong once. Here he keeps the list himself:
learned when the user explains a phrase ('when I say X I mean Y', or in a correction: 'my writing app is Notepad'),
shown to him whenever a request uses the phrase, and open to the user ('what do you think "the dashboard" means?',
'forget what "X" means'). A few meanings that were already fixed in his instructions start the list.
"""
from __future__ import annotations

import json
import re
import time

KEY = "dictionary:words"
MAX_WORDS = 80

DEFAULTS = {     # already part of Tony's instructions; listed so the user can see (and change) them
    "the dashboard": "Blogger's stats page for your blog (not Tony's own dashboard window)",
    "blogger tabs": "the sections of the Blogger dashboard (Posts, Stats, Comments, Earnings, Pages, Layout, Theme, "
                    "Settings), not the browser's open tabs",
    "the earnings page": "the Earnings section of your Blogger (where AdSense status shows)",
}

_Q = "[\"“”'‘’]"
# said in so many words: always a definition
EXPLICIT = [
    re.compile(rf"\b(?:when|whenever|if) i say {_Q}?(?P<p>.+?){_Q}?,? i(?: actually| really)? mean {_Q}?(?P<m>.+?){_Q}?[.!]*$", re.I),
    re.compile(rf"\bby {_Q}?(?P<p>.+?){_Q}?,? i(?: actually| really)? mean {_Q}?(?P<m>.+?){_Q}?[.!]*$", re.I),
    re.compile(rf"{_Q}(?P<p>[^\"“”]{{2,60}}?){_Q} (?:means|refers to|is my (?:word|name) for) {_Q}?(?P<m>.+?){_Q}?[.!]*$", re.I),
]
# only inside a correction ('That isn't what I wanted. My writing app is Notepad, not WordPad')
LOOSE = re.compile(r"\b(?P<p>(?:my|the|our) [\w' -]{2,40}?) (?:is|are|means) (?P<m>[^.,;!?]{2,80}?)(?:,| not\b| and not\b|[.;!?]|$)",
                   re.I)
NOT_A_PHRASE = re.compile(r"\b(mum|mom|mother|dad|father|wife|husband|son|daughter|brother|sister|friend|boss|name|"
                          r"birthday|problem|issue|question|point|thing|plan|idea|answer|reason)\b", re.I)


# 'the page is wrong', 'the drafts page is what I want': a remark, not what a phrase means
NOT_A_MEANING = re.compile(r"(what|where|which|that|this|it|not|too|very|so|wrong|right|fine|ok(ay)?|there|here|still|"
                           r"already|broken|open|closed|missing|empty|slow|bad|good|done|ready|the one|supposed)\b", re.I)


def _norm(s: str) -> str:
    s = (s or "").lower().replace("’", "'")
    return " ".join(re.sub(r"[^\w' ]+", " ", s).split())


def load(memory) -> dict[str, dict]:
    try:
        d = json.loads(memory.kv_get(KEY, "{}") or "{}") if memory is not None else {}
        return d if isinstance(d, dict) else {}
    except (ValueError, AttributeError):
        return {}


def _save(memory, d: dict) -> None:
    keep = dict(sorted(d.items(), key=lambda kv: kv[1].get("t", 0))[-MAX_WORDS:])
    memory.kv_set(KEY, json.dumps(keep, ensure_ascii=False))


def everything(memory) -> dict[str, str]:
    """phrase -> meaning: the defaults, with the user's own entries on top (an entry with no meaning removes one)."""
    out = dict(DEFAULTS)
    for k, v in load(memory).items():
        if v.get("means"):
            out[k] = v["means"]
        else:
            out.pop(k, None)
    return out


def add(memory, phrase: str, means: str) -> tuple[str, str] | None:
    p, m = _norm(phrase), " ".join((means or "").split()).strip(" .\"“”'")[:200]
    if memory is None or len(p) < 2 or len(p) > 60 or not m or _norm(m) == p:
        return None
    d = load(memory)
    d[p] = {"means": m, "at": time.strftime("%d %b %Y"), "t": time.time()}
    _save(memory, d)
    return p, m


def remove(memory, phrase: str) -> bool:
    p = _norm(re.sub(r"^(what|forget|remove|delete)\b|\bmeans?\b", " ", phrase or "", flags=re.I))
    d = load(memory)
    hit = p if p in everything(memory) else next((k for k in everything(memory) if p and (p in k or k in p)), "")
    if not hit:
        return False
    d[hit] = {"means": "", "at": time.strftime("%d %b %Y"), "t": time.time()}    # hides a default too
    _save(memory, d)
    return True


def extract(user_text: str, correcting: bool = False) -> tuple[str, str] | None:
    """A definition the user gives in this message. -> (phrase, meaning) or None. The loose form ('my X is Y') counts
    only inside a correction, so 'my mum is sick' is never a dictionary entry."""
    t = " ".join((user_text or "").split())
    for sentence in re.split(r"(?<=[.!?])\s+", t):
        for pat in EXPLICIT:
            m = pat.search(sentence)
            if m and 1 < len(m.group("p")) <= 60:
                return m.group("p").strip(), m.group("m").strip()
    if correcting:
        for sentence in re.split(r"(?<=[.!?])\s+", t):
            m = LOOSE.search(sentence)
            if (m and not NOT_A_PHRASE.search(m.group("p")) and len(m.group("m").split()) <= 8
                    and not NOT_A_MEANING.match(m.group("m").strip())):
                return m.group("p").strip(), m.group("m").strip()
    return None


def learn(memory, user_text: str, correcting: bool = False, suggested: dict | None = None) -> tuple[str, str] | None:
    """Save a definition from this message. `suggested` = a model's reading of it ({"phrase","means"}): accepted only
    when both parts are really in the user's words and the message is a correction or says 'mean(s)'."""
    got = extract(user_text, correcting)
    if got is None and suggested:
        p, m = str(suggested.get("phrase") or ""), str(suggested.get("means") or "")
        src = _norm(user_text)
        cue = correcting or re.search(r"\b(mean|means|meant|refers? to|is called)\b", user_text or "", re.I)
        if cue and p and m and _norm(p) in src and all(w in src.split() for w in _norm(m).split()[:6]) \
                and not NOT_A_PHRASE.search(p):
            got = (p, m)
    return add(memory, *got) if got else None


def used_in(memory, user_text: str) -> dict[str, str]:
    """The entries whose phrase appears in this request (whole words)."""
    t = f" {_norm(user_text)} "
    out = {}
    for phrase, means in everything(memory).items():
        core = re.sub(r"^(the|my|our) ", "", phrase)
        if f" {phrase} " in t or (len(core.split()) >= 2 and f" {core} " in t):
            out[phrase] = means
    return out


def block(found: dict[str, str]) -> str:
    if not found:
        return ""
    return ("\n\nTHE USER'S OWN WORDS in this request (what THEY mean by them; use these meanings):\n"
            + "\n".join(f"- “{p}” = {m}" for p, m in found.items()))


def noted(entry: tuple[str, str]) -> str:
    return f"(Noted: when you say “{entry[0]}”, you mean {entry[1]}. Say “forget what “{entry[0]}” means” if that's wrong.)"


def describe(memory, phrase: str = "") -> str:
    words = everything(memory)
    if phrase:
        p = _norm(re.sub(r"\b(what|do|you|think|does|mean|means|by)\b", " ", phrase, flags=re.I))
        hit = {k: v for k, v in words.items() if p and (p == k or p in k or k in p)}
        if not hit:
            return (f"I have no special meaning saved for “{phrase.strip()}”: I take it as the words say. Tell me "
                    "“when I say … I mean …” and I'll keep it.")
        return "\n".join(f"When you say “{k}”, I take it to mean: {v}." for k, v in hit.items())
    if not words:
        return "I haven't saved any of your own words yet. Tell me “when I say … I mean …”."
    return "Your words, as I understand them:\n" + "\n".join(f"- “{k}” = {v}" for k, v in sorted(words.items()))
