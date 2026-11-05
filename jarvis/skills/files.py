"""File skills, sandboxed to config `files.allowed_dirs`."""
from __future__ import annotations

from pathlib import Path

from jarvis.config import expand

from .base import Skill, SkillError

MAX_READ = 20000


class _FileSkill(Skill):
    def roots(self) -> list[Path]:
        return [expand(d) for d in self.ctx.config.get("files", {}).get("allowed_dirs", [])]

    def resolve(self, path: str) -> Path:
        roots = self.roots()
        if not roots:
            raise SkillError("no allowed directories configured (files.allowed_dirs)")
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = roots[0] / p
        p = p.resolve()
        if not any(p == r or r in p.parents for r in roots):
            raise SkillError(f"{p} is outside allowed directories: {', '.join(map(str, roots))}")
        return p


class ReadFile(_FileSkill):
    name = "read_file"
    keywords = "open file contents txt md notes.md say"
    description = "Read a text file from the user's allowed folders."
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def run(self, path: str) -> str:
        p = self.resolve(path)
        if not p.is_file():
            raise SkillError(f"not a file: {p}")
        text = p.read_text(encoding="utf-8", errors="replace")
        return text if len(text) <= MAX_READ else text[:MAX_READ] + f"\n... [truncated, {len(text)} chars total]"


class ListDir(_FileSkill):
    name = "list_dir"
    keywords = "show files folder contents what is in directory ls browse"
    description = "List files and folders in a directory inside the user's allowed folders."
    parameters = {"type": "object", "properties": {"path": {"type": "string", "default": "."}}}

    def run(self, path: str = ".") -> str:
        p = self.resolve(path)
        if not p.is_dir():
            raise SkillError(f"not a directory: {p}")
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:200]
        return f"{p}\n" + "\n".join(f"{'[dir] ' if e.is_dir() else ''}{e.name}" for e in entries) if entries else f"{p} is empty"


class SearchFiles(_FileSkill):
    name = "search_files"
    description = "Find files by name pattern (glob like *.pdf) and optionally containing some text, inside allowed folders."
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "glob, e.g. *.txt or report*"},
            "contains": {"type": "string", "description": "optional text the file must contain"},
            "path": {"type": "string", "default": "."},
        },
        "required": ["pattern"],
    }

    def run(self, pattern: str, contains: str | None = None, path: str = ".") -> str:
        base = self.resolve(path)
        hits = []
        for f in base.rglob(pattern):
            if not f.is_file():
                continue
            if contains:
                try:
                    if contains.lower() not in f.read_text(encoding="utf-8", errors="ignore").lower():
                        continue
                except OSError:
                    continue
            hits.append(str(f))
            if len(hits) >= 50:
                break
        return "\n".join(hits) or "No matching files."


class WriteFile(_FileSkill):
    name = "write_file"
    description = "Create or overwrite (or append to) a text file inside the user's allowed folders."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "append": {"type": "boolean", "default": False},
        },
        "required": ["path", "content"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        mode = "append to" if args.get("append") else "write"
        return f"{mode} {args.get('path')} ({len(args.get('content', ''))} chars)"

    def run(self, path: str, content: str, append: bool = False) -> str:
        p = self.resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a" if append else "w", encoding="utf-8") as f:
            f.write(content)
        return f"{'Appended' if append else 'Wrote'} {len(content)} chars to {p}"
