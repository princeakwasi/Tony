"""Read PDFs, Word documents and other text formats from the allowed folders."""
from __future__ import annotations

import csv
import io

from .base import SkillError
from .files import MAX_READ, _FileSkill


def pdf_text(path, start: int, end: int) -> tuple[str, int]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    n = len(reader.pages)
    parts = []
    for i in range(max(0, start - 1), min(n, end)):
        parts.append(f"--- page {i + 1} ---\n{reader.pages[i].extract_text() or ''}")
    return "\n".join(parts), n


def docx_text(path) -> str:
    import docx

    d = docx.Document(str(path))
    out = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            out.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(out)


DOC_EXTS = {".pdf", ".docx", ".csv", ".md", ".txt", ".html", ".htm"}
SKIP_DIRS = {"appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "library", "site-packages"}


def _walk(folder, depth: int):
    """Files and folders under `folder`, at most `depth` levels down, skipping hidden/system folders."""
    try:
        entries = sorted(folder.iterdir(), key=lambda x: x.name.lower())
    except OSError:
        return
    for e in entries:
        if e.name.startswith((".", "$")) or e.name.lower() in SKIP_DIRS:
            continue
        yield e
        if depth > 0 and e.is_dir():
            yield from _walk(e, depth - 1)


class ReadDocument(_FileSkill):
    name = "read_document"
    description = ("Read a PDF, Word (.docx), CSV, Markdown or text document so you can summarise or answer questions about "
                   "it. You do NOT need the exact path: give `path` as a full path, a folder (\"Desktop/YouTube\": it reads "
                   "the document there, or lists them if there are several), or just part of the file or folder name "
                   "(\"youtube\", \"invoice march\"): this tool finds it on the Desktop, in Documents and Downloads. "
                   "Never tell the user you can't see their files or need the exact name: call this with what you know.")
    keywords = "pdf document word docx summarise summarize"
    triggers = r"\b(pdf|docx|document)\b"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "full path, a folder, or words from the file/folder name"},
            "start_page": {"type": "integer", "minimum": 1, "default": 1, "description": "PDF only"},
            "end_page": {"type": "integer", "minimum": 1, "default": 30, "description": "PDF only"},
        },
        "required": ["path"],
    }

    # ---- finding the document ----------------------------------------------------------------
    def _places(self):
        from pathlib import Path
        home = Path.home()
        seen, out = set(), []
        for p in [*self.roots()[1:], home / "Desktop", home / "Documents", home / "Downloads", *self.roots()[:1]]:
            try:
                r = p.resolve()
            except OSError:
                continue
            if r.is_dir() and r not in seen:
                seen.add(r)
                out.append(r)
        return out

    def _allowed(self, p) -> bool:
        try:
            self.resolve(str(p))
            return True
        except SkillError:
            return False

    def _docs_in(self, folder):
        docs = [f for f in _walk(folder, 2) if f.is_file() and f.suffix.lower() in DOC_EXTS and self._allowed(f)]
        return sorted(docs, key=lambda f: f.stat().st_mtime, reverse=True)

    def locate(self, query: str):
        """-> a file Path, or raises SkillError whose text lists the choices (so the model can ask or pick)."""
        from pathlib import Path
        q = (query or "").strip().strip('"').strip("'")
        places = self._places()
        if not q:
            recent = sorted((f for pl in places[:3] for f in self._docs_in(pl)), key=lambda f: f.stat().st_mtime, reverse=True)[:10]
            raise SkillError("which document? Recent ones: " + ("; ".join(str(f) for f in recent) or "none found"))
        cands = []
        p = Path(q).expanduser()
        if p.is_absolute():
            cands.append(p)
        else:
            cands += [pl / q for pl in places] + [pl.parent / q for pl in places]   # "Desktop/YouTube" works too
        for c in cands:
            try:
                c = c.resolve()
            except OSError:
                continue
            if c.is_file():
                return self.resolve(str(c))
            if c.is_dir() and self._allowed(c):
                return self._pick_from(c)
        # not a real path: match the words against file and folder names
        words = [w for w in __import__("re").split(r"[\s/\\_.,-]+", q.lower()) if w and w not in
                 ("the", "a", "in", "on", "my", "folder", "file", "pdf", "document", "desktop", "documents", "downloads")]
        if not words:
            words = [q.lower()]
        files, folders = [], []
        for pl in places:
            for e in _walk(pl, 3):
                name = e.name.lower()
                if all(w in name for w in words) and self._allowed(e):
                    (folders if e.is_dir() else files).append(e)
        files = list(dict.fromkeys(f.resolve() for f in files if f.suffix.lower() in DOC_EXTS))   # same file via two places
        folders = list(dict.fromkeys(d.resolve() for d in folders))
        if len(files) == 1:
            return files[0]
        if files:
            pdfs = [f for f in files if f.suffix.lower() == ".pdf"]
            if len(pdfs) == 1:
                return pdfs[0]
            raise SkillError("several documents match; ask which one, then call again with its full path: "
                             + "; ".join(str(f) for f in files[:12]))
        if folders:
            return self._pick_from(folders[0])
        raise SkillError(f"I couldn't find a document or folder matching '{q}' on the Desktop, in Documents or Downloads. "
                         "Use list_dir or search_files to look, or ask the user where it is.")

    def _pick_from(self, folder):
        docs = self._docs_in(folder)
        if not docs:
            raise SkillError(f"the folder {folder} has no PDF/Word/text documents in it")
        pdfs = [d for d in docs if d.suffix.lower() == ".pdf"]
        if len(docs) == 1:
            return docs[0]
        if len(pdfs) == 1:
            return pdfs[0]
        raise SkillError(f"the folder {folder} has {len(docs)} documents; ask which one, then call again with its full "
                         "path: " + "; ".join(str(d) for d in docs[:15]))

    def run(self, path: str = "", start_page: int = 1, end_page: int = 30) -> str:
        p = self.locate(path)
        ext = p.suffix.lower()
        header = ""
        try:
            if ext == ".pdf":
                text, n = pdf_text(p, start_page, end_page)
                header = f"[{p.name}: {n} pages, showing {start_page}-{min(end_page, n)}]\n"
                if not text.strip() or all(not ln.strip() or ln.startswith("--- page") for ln in text.splitlines()):
                    text += "\n(no extractable text: probably a scanned PDF that needs OCR)"
            elif ext == ".docx":
                text = docx_text(p)
            elif ext == ".csv":
                rows = list(csv.reader(io.StringIO(p.read_text(encoding="utf-8", errors="replace"))))
                header = f"[{p.name}: {len(rows)} rows]\n"
                text = "\n".join(" | ".join(r) for r in rows[:300])
            else:
                text = p.read_text(encoding="utf-8", errors="replace")
        except ImportError as e:
            raise SkillError(f"missing library for {ext}: {e.name}. Run: pip install -e .") from e
        except SkillError:
            raise
        except Exception as e:
            raise SkillError(f"couldn't read {p.name}: {e}") from e
        if len(text) > MAX_READ:
            text = text[:MAX_READ] + f"\n... [truncated at {MAX_READ} chars; request later pages/sections]"
        return header + text


def extract_text(path) -> str:
    """Full text of a supported document (no truncation). Used by summarisation and the knowledge base."""
    from pathlib import Path

    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".pdf":
        return pdf_text(p, 1, 10_000)[0]
    if ext == ".docx":
        return docx_text(p)
    if ext in {".html", ".htm"}:
        from .web import html_to_text
        return html_to_text(p.read_text(encoding="utf-8", errors="replace"))
    return p.read_text(encoding="utf-8", errors="replace")
