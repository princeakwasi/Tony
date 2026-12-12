"""File skills, sandboxed to config `files.allowed_dirs`."""
from __future__ import annotations

import re
from pathlib import Path

from jarvis import spill
from jarvis.config import expand

from .base import Skill, SkillError

MAX_READ = 20000


# Never readable/writable by the file tools, even inside allowed folders: keys, sign-ins, browser password stores.
DEFAULT_BLOCKED_DIRS = ["~/.jarvis", "~/.ssh", "~/.aws", "~/.gnupg", "~/.azure", "~/.kube", "~/.docker",
                        "~/.config/gcloud", "~/AppData", "~/Library/Keychains", "~/Library/Application Support",
                        "~/Library/Cookies"]
SECRET_FILE = re.compile(r"(^\.env(\..*)?$|^client_secret.*\.json$|^google_token\.json$|\.pem$|\.key$|\.p12$|\.pfx$"
                         r"|^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$|^\.netrc$|^\.git-credentials$|^credentials(\.json)?$)", re.I)


class _FileSkill(Skill):
    def roots(self) -> list[Path]:
        # a bare `~` in YAML loads as None: it means the home folder, never a crash
        roots = [expand("~" if d is None else str(d)) for d in (self.ctx.config.get("files", {}) or {}).get("allowed_dirs") or []]
        try:  # the real Documents and Desktop (often inside OneDrive on Windows) are always reachable
            from .blog import desktop_dir, documents_dir
            docs = documents_dir().resolve()
            plain = expand("~/Documents")
            if plain in roots and not plain.is_dir() and docs != plain:
                roots[roots.index(plain)] = docs           # "~/Documents" in the config means the real one
            for extra in (docs, desktop_dir().resolve()):
                if extra not in roots:
                    roots.append(extra)
        except Exception:
            pass
        return roots

    def base(self, roots: list[Path]) -> Path:
        """Where a bare name like 'notes.txt' goes: the first allowed folder that exists."""
        return next((r for r in roots if r.is_dir()), roots[0])

    def blocked(self) -> list[Path]:
        extra = self.ctx.config.get("files", {}).get("blocked_dirs", []) or []
        return [expand(str(d)) for d in DEFAULT_BLOCKED_DIRS + list(extra) if d]

    def resolve(self, path: str) -> Path:
        roots = self.roots()
        if not roots:
            raise SkillError("no allowed directories configured (files.allowed_dirs)")
        if not path or not str(path).strip():
            raise SkillError("no file or folder was given: pass its path or name")
        p = Path(str(path).strip()).expanduser()
        if not p.is_absolute():
            p = self.base(roots) / p
        p = p.resolve()
        if not any(p == r or r in p.parents for r in roots):
            raise SkillError(f"{p} is outside allowed directories: {', '.join(map(str, roots))}")
        if any(p == b or b in p.parents for b in self.blocked()) or SECRET_FILE.search(p.name):
            raise SkillError(f"{p} is off-limits: it may hold passwords, keys or sign-in data")
        return p

    def own_files(self, path, contains: bool = True) -> str | None:
        """Why this tool must not change `path` (it's Tony's own install or his personal data), else None.
        Paths this tool can't reach at all are left for run() to report."""
        from jarvis import selfguard
        if not path or not str(path).strip():
            return None
        try:
            p = self.resolve(path)
        except SkillError:
            return None
        return selfguard.reason(p, contains=contains)

    def guard(self, p: Path, contains: bool = True) -> None:
        from jarvis import selfguard
        why = selfguard.reason(p, contains=contains)
        if why:
            raise SkillError(why)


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
        return spill.clip(text)       # a long file: the start, and the rest kept for read_more


class ListDir(_FileSkill):
    name = "list_dir"
    keywords = ("show files folder contents what is in directory ls browse open my downloads documents desktop "
                "pictures music videos inside")
    triggers = (r"\b(downloads|documents|desktop|pictures|photos|music|videos)( folder)?\b"
                r"|\bwhat'?s in (my|the|this)\b.*\bfolder\b")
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
    keywords = "find locate where is my file lost cv resume passport scan photo picture document pdf search computer"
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
        import fnmatch
        import os
        import time
        base = self.resolve(path)
        hits, deadline, scanned = [], time.monotonic() + 15, 0
        skip = {"appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "site-packages", "library",
                "$recycle.bin", "windows", "program files", "program files (x86)", "programdata", ".cache", ".jarvis",
                "tonytools", "tonyapps", ".gradle", ".pub-cache", ".android", ".ollama"}
        pat = pattern.lower()

        def walk(d):
            nonlocal scanned
            try:
                with os.scandir(d) as it:
                    entries = sorted(it, key=lambda e: e.name.lower())
            except OSError:
                return
            for e in entries:
                if time.monotonic() > deadline or scanned > 60000:
                    return
                scanned += 1
                name = e.name
                if e.is_dir(follow_symlinks=False):
                    if name.startswith((".", "$")) or name.lower() in skip:
                        continue
                    yield from walk(e.path)
                elif fnmatch.fnmatch(name.lower(), pat):
                    yield Path(e.path)

        for f in walk(base):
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
        note = "\n(stopped after 15 s: search a smaller folder for more)" if time.monotonic() > deadline else ""
        return ("\n".join(hits) or "No matching files.") + note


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

    def precheck(self, args: dict) -> str | None:
        return self.own_files(args.get("path"), contains=False)

    def run(self, path: str, content: str, append: bool = False) -> str:
        from jarvis import undo
        p = self.resolve(path)
        self.guard(p, contains=False)
        existed = p.is_file()
        backup = undo.backup_file(self.ctx, p) if existed else ""   # so 'undo' can put the old contents back
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a" if append else "w", encoding="utf-8") as f:
            f.write(content)
        undo.record(self.ctx.memory, "file_write", {"path": str(p), "existed": existed, "backup": backup},
                    f"{'append to' if append else 'write'} {p.name}")
        return f"{'Appended' if append else 'Wrote'} {len(content)} chars to {p}"
