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


class ReadDocument(_FileSkill):
    name = "read_document"
    description = "Extract text from a PDF, Word (.docx), CSV, Markdown or text document so you can summarise or answer questions about it."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "start_page": {"type": "integer", "minimum": 1, "default": 1, "description": "PDF only"},
            "end_page": {"type": "integer", "minimum": 1, "default": 30, "description": "PDF only"},
        },
        "required": ["path"],
    }

    def run(self, path: str, start_page: int = 1, end_page: int = 30) -> str:
        p = self.resolve(path)
        if not p.is_file():
            raise SkillError(f"not a file: {p}")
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
