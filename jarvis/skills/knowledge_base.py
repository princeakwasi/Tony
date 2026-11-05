from __future__ import annotations

from pathlib import Path

from jarvis.memory.knowledge import KnowledgeBase

from .base import SkillError
from .documents import extract_text
from .files import _FileSkill


def kb(ctx) -> KnowledgeBase:
    m = ctx.memory
    inst = getattr(m, "_kb", None)
    if inst is None:
        inst = m._kb = KnowledgeBase(m, extract_text)
    return inst


class IndexDocuments(_FileSkill):
    name = "index_documents"
    description = ("Add a folder or file of the user's documents (PDF, Word, text, Markdown, notes) to their personal knowledge base, "
                   "so they can later be searched by meaning. Re-run to pick up changes.")
    keywords = "index learn ingest knowledge base my documents folder notes add teach read all files"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def run(self, path: str) -> str:
        p = self.resolve(path)
        if not p.exists():
            raise SkillError(f"not found: {p}")
        s = kb(self.ctx).index_path(p)
        msg = f"Indexed {s['indexed']} file(s) ({s['chunks']} chunks); {s['unchanged']} unchanged."
        if not self.ctx.memory.embedder.available:
            msg += " Embeddings are unavailable, so search will use keywords only until Ollama's embedding model is running."
        if s["failed"]:
            msg += f" Failed: {'; '.join(s['failed'][:5])}"
        return msg


class SearchKnowledge(_FileSkill):
    name = "search_knowledge"
    description = ("Search the user's personal knowledge base (their indexed documents and notes) by meaning, returning relevant "
                   "passages with file names. Use for questions about the user's own documents, work, studies or files.")
    keywords = "my documents knowledge base find in my files notes what does my lecture slides contract policy say"
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "k": {"type": "integer", "minimum": 1, "maximum": 15, "default": 5},
            "in_path": {"type": "string", "description": "optional: only files whose path contains this"},
        },
        "required": ["query"],
    }

    def run(self, query: str, k: int = 5, in_path: str = "") -> str:
        base = kb(self.ctx)
        if not base.sources():
            return "The knowledge base is empty. Use index_documents on a folder first."
        hits = base.search(query, k=k, path_filter=in_path)
        if not hits:
            return "No relevant passages found."
        return "\n\n".join(f"[{i+1}] {Path(h['path']).name} (part {h['chunk'] + 1}, score {h['score']})\n{h['text']}"
                           for i, h in enumerate(hits))


class ListKnowledge(_FileSkill):
    name = "list_knowledge"
    description = "List which documents are in the user's personal knowledge base."
    keywords = "knowledge base indexed documents what files do you know"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        src = kb(self.ctx).sources()
        if not src:
            return "The knowledge base is empty."
        return f"{len(src)} document(s), {sum(s['chunks'] for s in src)} chunks:\n" + "\n".join(
            f"- {s['path']} ({s['chunks']} chunks, {s['indexed'][:10]})" for s in src[:100])
