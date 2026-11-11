"""Skills that use the LLM itself as a sub-worker: multi-source research and long-document summarisation."""
from __future__ import annotations

import re

import json
from concurrent.futures import ThreadPoolExecutor

from jarvis.memory.extractor import parse_json_object
from jarvis.memory.knowledge import chunk_text

from .base import Skill, SkillError
from .documents import extract_text
from .files import _FileSkill
from .web import FetchPage

QUERY_PROMPT = """Write {n} diverse web search queries that together would answer the question below thoroughly.
Cover different angles (definitions, latest data, expert analysis, counterpoints). Return JSON: {{"queries": ["...", ...]}}

Question: {q}"""

SYNTH_PROMPT = """Answer the question using ONLY the numbered sources below. Cite sources inline like [1], [2].
Where sources disagree, say so. If they don't answer something, say what's missing. Be thorough but tight:
key findings first, then detail. End with a one-line confidence assessment.

Question: {q}

Sources:
{sources}"""

MAP_PROMPT = "Summarise this section of a document ({name}, part {i} of {n}). Keep facts, figures, names, decisions. Max 200 words.\n\n{text}"
REDUCE_PROMPT = """Combine these section summaries of "{name}" into one coherent summary.
{focus}Structure: a 2-3 sentence overview, then key points as bullets, then anything notable (numbers, deadlines, risks).

{parts}"""


def writer_role(router) -> str:
    """Long-form writing uses the `writer` model line-up when configured (keeps big jobs off the chat model's
    daily token budget); otherwise the normal chat line-up."""
    return "writer" if getattr(router, "chains", {}).get("writer") else "chat"


def _need_router(ctx):
    if ctx.router is None or not ctx.router.chains.get("chat"):
        raise SkillError("no chat model available")
    return ctx.router


def _search(query: str, n: int) -> list[dict]:
    try:
        from ddgs import DDGS
        return list(DDGS().text(query, max_results=n))
    except Exception:
        return []


class DeepResearch(Skill):
    name = "deep_research"
    description = ("Research a complex question thoroughly: runs several web searches, reads the best pages, and writes a "
                   "cited report. Use for in-depth questions, comparisons and decisions, not quick facts. Takes ~30-90s.")
    keywords = "research investigate in-depth thorough compare analysis report sources pros cons best which should I"
    parameters = {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "depth": {"type": "integer", "minimum": 2, "maximum": 6, "default": 3, "description": "number of search angles"},
        },
        "required": ["question"],
    }

    def run(self, question: str, depth: int = 3) -> str:
        router = _need_router(self.ctx)
        try:
            msg = router.chat("chat", [{"role": "user", "content": QUERY_PROMPT.format(n=depth, q=question)}],
                              temperature=0.3, json_mode=True)
            queries = [q for q in (parse_json_object(msg.content) or {}).get("queries", []) if isinstance(q, str)][:depth]
        except Exception:
            queries = []
        queries = queries or [question]

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda q: _search(q, 4), queries))
        seen, picked = set(), []
        for batch in zip(*[r + [None] * (4 - len(r)) for r in results]):  # round-robin across queries for diversity
            for r in batch:
                if r and r.get("href") and r["href"] not in seen:
                    seen.add(r["href"])
                    picked.append(r)
        picked = picked[:6]
        if not picked:
            raise SkillError("web search returned nothing (offline?)")

        fetcher = FetchPage(self.ctx)

        def read(r):
            try:
                return fetcher.run(url=r["href"], max_chars=3500)
            except Exception:
                return r.get("body", "")

        with ThreadPoolExecutor(max_workers=6) as pool:
            texts = list(pool.map(read, picked))
        sources = "\n\n".join(f"[{i+1}] {r.get('title','')} ({r['href']})\n{t}" for i, (r, t) in enumerate(zip(picked, texts)))
        report = router.chat("chat", [{"role": "user", "content": SYNTH_PROMPT.format(q=question, sources=sources)}],
                             temperature=0.2).content.strip()
        refs = "\n".join(f"[{i+1}] {r.get('title','')} - {r['href']}" for i, r in enumerate(picked))
        return f"{report}\n\nSources:\n{refs}\n(searched: {json.dumps(queries)})"


class SummarizeDocument(_FileSkill):
    name = "summarize_document"
    description = "Summarise a long document (PDF, Word, text) completely, section by section, even if it's hundreds of pages. Optionally focus on a question."
    keywords = "summarise summarize long document pdf report book paper key points tldr overview"
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "focus": {"type": "string", "description": "optional: what to focus on"}},
        "required": ["path"],
    }

    def run(self, path: str, focus: str = "") -> str:
        router = _need_router(self.ctx)
        p = self.resolve(path)
        if not p.is_file():
            raise SkillError(f"not a file: {p}")
        try:
            text = extract_text(p)
        except Exception as e:
            raise SkillError(f"couldn't read {p.name}: {e}") from e
        if not text.strip():
            raise SkillError(f"{p.name} has no extractable text (scanned PDF?)")
        sections = chunk_text(text, size=7000, overlap=300)
        if len(sections) > 40:
            raise SkillError(f"{p.name} is very long ({len(sections)} sections); summarise a page range with read_document instead")
        role = self.ctx.config.get("skills", {}).get("summarize_role", "chat")

        def summarise(args):
            i, sec = args
            return router.chat(role, [{"role": "user", "content": MAP_PROMPT.format(name=p.name, i=i, n=len(sections), text=sec)}],
                               temperature=0.1).content.strip()

        if len(sections) == 1:
            parts = [sections[0]]
        else:
            with ThreadPoolExecutor(max_workers=3) as pool:
                parts = list(pool.map(summarise, enumerate(sections, 1)))
        focus_line = f"Focus especially on: {focus}\n" if focus else ""
        joined = "\n\n".join(f"Part {i}: {s}" for i, s in enumerate(parts, 1))
        final = router.chat(role, [{"role": "user", "content": REDUCE_PROMPT.format(name=p.name, focus=focus_line, parts=joined)}],
                            temperature=0.1).content.strip()
        return f"[{p.name}: {len(text):,} chars, {len(sections)} section(s)]\n{final}"


class OvernightJob(Skill):
    name = "overnight_job"
    description = ("Queue a research job to do overnight and have a written report ready in the morning (e.g. 'tonight, "
                   "research the best phones under 3000 cedis'). Tony plans it, searches the web, reads sources and writes "
                   "a report with sources into Documents/Tony Reports, announced in the morning. now=true starts it at "
                   "once instead of tonight. Also lists jobs and their progress.")
    keywords = "overnight tonight while I sleep by morning research report job background later long task"
    triggers = r"\b(overnight|tonight|while i('?m| am)? (asleep|sleeping)|by (the )?morning)\b"
    direct = r"\b(overnight|night) (jobs?|reports?) (status|progress)\b|\bhow('s| is) (the|my) overnight\b"
    parameters = {"type": "object", "properties": {
        "task": {"type": "string", "description": "what to research, as fully as the user said it"},
        "now": {"type": "boolean", "default": False, "description": "start right away instead of tonight"},
        "deliver_at": {"type": "string", "description": "HH:MM to announce it (default 07:00)"}}}

    def run(self, task: str = "", now: bool = False, deliver_at: str = "") -> str:
        from jarvis import overnight as on
        cfg = self.ctx.config or {}
        st = on.settings(cfg)
        if not (task or "").strip():
            items = on.jobs(self.ctx.memory)[-8:]
            if not items:
                return "No overnight jobs yet."
            return "\n".join(f"- {j['task'][:70]}: {j['status'].replace('-delivered', '')}"
                              + (f" ({j.get('stage')})" if j["status"] == "running" and j.get("stage") else "")
                              + (f" -> {j['report']}" if j.get("report") else "") for j in items)
        if deliver_at and not re.fullmatch(r"\d{1,2}:\d{2}", deliver_at.strip()):
            raise SkillError("deliver_at must look like 07:00")
        job = on.add_job(self.ctx.memory, task, deliver=deliver_at.strip())
        if now:
            on.update(self.ctx.memory, job["id"], now=True)
            return ("Started now in the background: I'm researching it and will tell you as soon as the report is ready "
                    "(it lands in Documents/Tony Reports).")
        return (f"Queued for tonight: I'll start at {st['start']} and have the report ready by {deliver_at or st['deliver']} "
                "(in Documents/Tony Reports). Leave the laptop on and plugged in; I'll keep it awake while I work.")


class LearnAbout(Skill):
    name = "learn_about"
    description = ("Add a topic for Tony to study on his own (e.g. 'Ghana entertainment news', 'YouTube growth', 'side "
                   "businesses in Accra'). He researches it at night, keeps dated notes with sources in his knowledge "
                   "library and refreshes them every few days, then uses them in his answers. now=true studies it right away.")
    keywords = "learn about study research keep up with stay updated improve your knowledge teach yourself topic follow"
    triggers = r"\b(learn|study|keep up|stay (up ?to ?date|updated)|teach yourself|read up)\b.*\b(about|on|with)\b"
    parameters = {"type": "object", "properties": {"topic": {"type": "string"}, "now": {"type": "boolean", "default": False}},
                  "required": ["topic"]}

    def run(self, topic: str, now: bool = False) -> str:
        import threading

        from jarvis import selfstudy
        mem = self.ctx.memory
        added = selfstudy.add_topic(mem, topic)
        if now:
            item = next(i for i in selfstudy.topics(mem) if i["topic"].lower() == " ".join(topic.split()).lower())
            threading.Thread(target=lambda: selfstudy.study(mem, self.ctx, item), daemon=True, name="study").start()
            return (f"Studying '{topic}' now in the background; the notes go into Documents/Tony Knowledge and I'll use them "
                    "from then on.")
        st = selfstudy.settings(self.ctx.config or {})
        return ((f"Added '{topic}' to my study list. " if added else f"'{topic}' is already on my study list. ")
                + f"I study up to {st['topics_per_night']} topic(s) a night (while the laptop is on) and refresh each one "
                f"every {st['refresh_days']} days.")


class WhatIveLearned(Skill):
    name = "what_have_you_learned"
    description = "List the topics Tony studies on his own, when each was last studied, and where the notes are. Can also stop studying one."
    keywords = "what have you learned studied topics knowledge notes study list stop learning"
    direct = r"\bwhat (have|did) you (learn|learnt|learned|study|studied)\b|\b(your|my) study (list|topics)\b"
    parameters = {"type": "object", "properties": {"stop": {"type": "string", "description": "words of a topic to stop studying"}}}

    def run(self, stop: str = "") -> str:
        from jarvis import selfstudy
        mem = self.ctx.memory
        if stop:
            gone = selfstudy.remove_topic(mem, stop)
            return ("Stopped studying: " + ", ".join(gone) + " (its notes are deleted).") if gone else f"No topic matches '{stop}'."
        items = selfstudy.topics(mem)
        if not items:
            return "I'm not studying anything yet. Tell me 'learn about …' and I'll research it at night."
        return "What I study on my own:\n" + "\n".join(
            f"- {i['topic']}: " + (f"last studied {i['studied']}" if i.get("studied") else "not studied yet (tonight)")
            for i in items) + f"\nMy notes: {selfstudy.folder()}"
