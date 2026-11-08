"""Skills that use the LLM itself as a sub-worker: multi-source research and long-document summarisation."""
from __future__ import annotations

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
