"""What Tony knows about HIMSELF, taken from what he really is: his tools' own descriptions and the explanations
written at the top of each of his parts. So 'can you do X?' and 'how does Y work?' are answered from fact, not from a
model's guess about what an assistant like him might do.
"""
from __future__ import annotations

import importlib
import re

FEATURES = [   # (what the user might call it, the part of Tony whose own explanation answers it)
    ("watching a page until something happens (keep an eye on)", "jarvis.watchers"),
    ("fixing my own problems, self-repair, cleaning Blogger drafts", "jarvis.repair"),
    ("skills I wrote myself: checks, disabling and restoring them", "jarvis.skills.custom"),
    ("rewriting a broken skill I wrote myself", "jarvis.skill_repair"),
    ("the daily Blogger report and the draft cleaner", "jarvis.blog_report"),
    ("acting when you don't answer, approvals, autonomy, quiet hours", "jarvis.autonomy"),
    ("doing several tasks at the same time, background tasks", "jarvis.jobs"),
    ("learning from corrections and from my own mistakes, lessons", "jarvis.lessons"),
    ("your own words and what they mean, my dictionary", "jarvis.dictionary"),
    ("standing rules: always, never, from now on", "jarvis.rules"),
    ("the weekly review of what I learned", "jarvis.review"),
    ("remembered facts that go out of date", "jarvis.memory.freshness"),
    ("updating myself, new versions, tests before installing", "jarvis.updater"),
    ("testing myself, self-test", "jarvis.selftest"),
    ("the daily self-check, health", "jarvis.selfcheck"),
    ("the problem report, diagnostics", "jarvis.diagnostics"),
    ("the active task: continue, try again, corrections", "jarvis.agent.task"),
    ("choosing tools and reading a request: steps, the check before replying", "jarvis.agent.picker"),
    ("the screen, mouse and keyboard taken in turns", "jarvis.agent.leases"),
    ("my map of your Blogger site", "jarvis.blogger_map"),
    ("phone calls on Telegram", "jarvis.integrations.phone_call"),
    ("studying topics by myself at night, my knowledge library", "jarvis.selfstudy"),
    ("asking Claude Code in your terminal to fix code problems (the blog's ads.txt, my own bugs)", "jarvis.skills.claude_code"),
    ("writing and publishing static pages on your Blogger blog (About, Contact, Privacy Policy...)", "jarvis.skills.blog_pages"),
    ("seeing where your mouse is and what it points at, even while you talk to me", "jarvis.skills.mouse_skill"),
    ("hearing you say Hey Tony with no browser or Space bar, my ears, the microphone", "jarvis.ears"),
    ("what I know about myself, my manual", "jarvis.selfknowledge"),
]
GENERIC = {"ask_user", "set_model_mode", "web_search", "about_me", "list_skills"}


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", (s or "").lower())
            if w not in {"the", "and", "you", "your", "how", "does", "can", "what", "work", "works", "that", "this",
                         "for", "with", "are", "tony", "when", "from", "have", "about", "feature", "thing"}}


def _doc(module: str) -> str:
    try:
        return " ".join((importlib.import_module(module).__doc__ or "").split())
    except Exception:
        return ""


def first_sentence(text: str, limit: int = 200) -> str:
    t = " ".join((text or "").split())
    return re.split(r"(?<=[.!?])\s", t, maxsplit=1)[0][:limit]


def can(registry, what: str, limit: int = 6) -> str:
    """'Can you …?': the tools that really do it, in their own words; or plainly that none does."""
    hits = []
    for sk in registry.select(what, 10):
        if sk.name in GENERIC:
            continue
        score = registry.lexical_score(what, sk)
        triggered = bool(sk.triggers and re.search(sk.triggers, what, re.I))
        if score > 0 or triggered:
            hits.append((score + (5 if triggered else 0), sk))
    hits.sort(key=lambda x: -x[0])
    if not hits:
        return (f"I have no tool that does that ({len(registry.skills)} tools checked). I can write a new one with "
                "create_skill if you describe what it should do.")
    lines = [f"- {sk.name}: {first_sentence(sk.description)}"
             + (" (asks your approval first)" if getattr(sk, "risky", False) else "") for _, sk in hits[:limit]]
    return "Yes. These tools of mine do that:\n" + "\n".join(lines)


def how(what: str, limit: int = 2, chars: int = 900) -> str:
    """'How does … work?': the explanation written in that part of Tony."""
    want = _words(what)
    scored = []
    for title, module in FEATURES:
        doc = _doc(module)
        if not doc:
            continue
        s = 3 * len(want & _words(title)) + len(want & _words(doc[:600]))
        if s:
            scored.append((s, title, doc))
    scored.sort(key=lambda x: -x[0])
    if not scored:
        return ("I have no written explanation of that part of me. Ask “can you …?” for what my tools do, or “send me "
                "your manual”.")
    return "\n\n".join(f"{title.split(',')[0].capitalize()}:\n{doc[:chars]}" for _, title, doc in scored[:limit])


def manual(registry) -> str:
    """Everything, as one text: how each part works, then every tool by area."""
    try:
        from jarvis.skills.meta import _area
    except Exception:
        _area = lambda sk: "tools"
    out = ["TONY'S MANUAL (made from what I really am: my own tools and the explanations in my parts)", "",
           "HOW MY PARTS WORK", ""]
    for title, module in FEATURES:
        doc = _doc(module)
        if doc:
            out += [title.split(",")[0].upper(), doc, ""]
    groups: dict[str, list] = {}
    for sk in registry.skills.values():
        groups.setdefault(_area(sk), []).append(sk)
    out += [f"MY {len(registry.skills)} TOOLS, BY AREA", ""]
    for area, items in sorted(groups.items()):
        out.append(area.upper())
        out += [f"- {sk.name}: {first_sentence(sk.description, 260)}" for sk in sorted(items, key=lambda x: x.name)]
        out.append("")
    return "\n".join(out)
