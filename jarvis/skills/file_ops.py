"""File management inside the allowed folders. Deletes go to the system trash (recoverable)."""
from __future__ import annotations

import os
import shutil
import tarfile
import zipfile
from collections import defaultdict
from pathlib import Path

from .base import SkillError
from .download import unique
from .files import _FileSkill

CATEGORIES = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp", ".svg", ".tiff"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".xls", ".xlsx", ".csv", ".ppt", ".pptx", ".epub"},
    "Audio": {".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg"},
    "Video": {".mp4", ".mkv", ".mov", ".avi", ".webm"},
    "Archives": {".zip", ".tar", ".gz", ".rar", ".7z", ".bz2", ".xz"},
    "Installers": {".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".ipynb", ".java", ".c", ".cpp", ".go", ".rs", ".sh"},
}


def category(p: Path) -> str:
    ext = p.suffix.lower()
    return next((c for c, exts in CATEGORIES.items() if ext in exts), "Other")


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


class FindLargeFiles(_FileSkill):
    name = "find_large_files"
    description = "Find the biggest files in a folder to free up disk space."
    keywords = "large big files disk space full free up storage cleanup biggest"
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "default": "."}, "min_mb": {"type": "number", "minimum": 0, "default": 50},
                       "count": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15}},
    }

    def run(self, path: str = ".", min_mb: float = 50, count: int = 15) -> str:
        base = self.resolve(path)
        found = []
        for d, _, files in os.walk(base):
            for f in files:
                fp = Path(d) / f
                try:
                    size = fp.stat().st_size
                except OSError:
                    continue
                if size >= min_mb * 2**20:
                    found.append((size, fp))
        found.sort(reverse=True)
        if not found:
            return f"No files over {min_mb:g} MB in {base}."
        total = sum(s for s, _ in found)
        return f"{len(found)} file(s) over {min_mb:g} MB, {human(total)} total:\n" + "\n".join(f"{human(s):>10}  {p}" for s, p in found[:count])


class MoveFile(_FileSkill):
    name = "move_file"
    description = "Move or rename a file or folder within the allowed folders."
    keywords = "move rename file folder relocate"
    parameters = {
        "type": "object",
        "properties": {"source": {"type": "string"}, "destination": {"type": "string"}, "overwrite": {"type": "boolean", "default": False}},
        "required": ["source", "destination"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"move {args.get('source')} -> {args.get('destination')}"

    def precheck(self, args: dict) -> str | None:
        why = self.own_files(args.get("source"))
        if why or not args.get("destination"):
            return why
        try:
            src, dst = self.resolve(args["source"]), self.resolve(args["destination"])
        except SkillError:
            return None
        from jarvis import selfguard
        return selfguard.reason(dst / src.name if dst.is_dir() else dst, contains=False)

    def run(self, source: str, destination: str, overwrite: bool = False) -> str:
        src, dst = self.resolve(source), self.resolve(destination)
        if not src.exists():
            raise SkillError(f"not found: {src}")
        if dst.is_dir():
            dst = dst / src.name
        self.guard(src)
        self.guard(dst, contains=False)
        if dst.exists() and not overwrite:
            raise SkillError(f"{dst} already exists (set overwrite to replace)")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        from jarvis import undo
        undo.record(self.ctx.memory, "file_move", {"src": str(src), "dst": str(dst)}, f"move {src.name} -> {dst}")
        return f"Moved to {dst}"


class DeleteFile(_FileSkill):
    name = "delete_file"
    description = "Delete a file or folder by moving it to the system trash/recycle bin (recoverable)."
    keywords = "delete remove trash bin file folder"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"move {args.get('path')} to the trash"

    def precheck(self, args: dict) -> str | None:
        return self.own_files(args.get("path"))

    def run(self, path: str) -> str:
        p = self.resolve(path)
        if not p.exists():
            raise SkillError(f"not found: {p}")
        self.guard(p)
        if p in self.roots():
            raise SkillError("refusing to delete an allowed root folder")
        try:
            from send2trash import send2trash
        except ImportError as e:
            raise SkillError("send2trash not installed") from e
        send2trash(str(p))
        return f"Moved {p} to the trash."


class CreateFolder(_FileSkill):
    name = "create_folder"
    description = "Create a new folder (and any missing parent folders)."
    keywords = "create make new folder directory mkdir"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def run(self, path: str) -> str:
        p = self.resolve(path)
        if p.exists() and not p.is_dir():
            raise SkillError(f"there's already a FILE called {p.name} there; pick another folder name")
        existed = p.is_dir()
        if not existed:
            self.guard(p, contains=False)                  # a new folder inside Tony's own files
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise SkillError(f"couldn't create {p}: {e.strerror or e}") from e
        if not existed:                                    # only offer to undo a folder we actually made
            from jarvis import undo
            undo.record(self.ctx.memory, "folder_create", {"path": str(p)}, f"create folder {p.name}")
        return f"Folder ready: {p}"


class OrganizeFolder(_FileSkill):
    name = "organize_folder"
    description = ("Tidy a messy folder (e.g. Downloads, Desktop) by sorting files into subfolders by type: Images, Documents, "
                   "Audio, Video, Archives, Installers, Code, Other. Use preview first to show the plan.")
    keywords = "organize organise tidy clean up sort messy downloads desktop folder"
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "preview": {"type": "boolean", "default": True}},
        "required": ["path"],
    }

    def is_risky(self, args: dict) -> bool:
        return not args.get("preview", True)

    def run(self, path: str, preview: bool = True) -> str:
        base = self.resolve(path)
        if not base.is_dir():
            raise SkillError(f"not a folder: {base}")
        from jarvis import selfguard
        plan: dict[str, list[Path]] = defaultdict(list)
        for f in base.iterdir():                           # Tony's own files (setup.bat, config.yaml...) stay put
            if f.is_file() and not f.name.startswith(".") and not selfguard.reason(f, contains=False):
                plan[category(f)].append(f)
        if not plan:
            return "Nothing to organise (no loose files)."
        summary = ", ".join(f"{len(v)} -> {k}/" for k, v in sorted(plan.items()))
        if preview:
            return f"Plan for {base}: {summary}. Call again with preview=false to apply."
        moved = 0
        for cat, files in plan.items():
            (base / cat).mkdir(exist_ok=True)
            for f in files:
                shutil.move(str(f), str(unique(base / cat / f.name)))
                moved += 1
        return f"Organised {moved} files in {base}: {summary}"


class ZipFiles(_FileSkill):
    name = "zip_files"
    description = "Compress files or a folder into a .zip archive."
    keywords = "zip compress archive pack folder files"
    parameters = {
        "type": "object",
        "properties": {"paths": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "output": {"type": "string"}},
        "required": ["paths", "output"],
    }

    def run(self, paths: list[str], output: str) -> str:
        out = self.resolve(output if output.endswith(".zip") else output + ".zip")
        self.guard(out, contains=False)
        out = unique(out)
        srcs = [self.resolve(p) for p in paths]
        missing = [str(s) for s in srcs if not s.exists()]
        if missing:
            raise SkillError(f"not found: {', '.join(missing)}")
        n = 0
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for s in srcs:
                items = [s] if s.is_file() else [f for f in s.rglob("*") if f.is_file()]
                for f in items:
                    z.write(f, f.relative_to(s.parent))
                    n += 1
        return f"Created {out} ({n} files, {human(out.stat().st_size)})"


class ExtractArchive(_FileSkill):
    name = "extract_archive"
    description = "Extract a .zip or .tar(.gz) archive into a folder."
    keywords = "unzip extract decompress open archive zip tar"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}, "destination": {"type": "string"}}, "required": ["path"]}

    def run(self, path: str, destination: str = "") -> str:
        src = self.resolve(path)
        if not src.is_file():
            raise SkillError(f"not a file: {src}")
        stem = src.name.split(".")[0]
        dest = self.resolve(destination) if destination else unique(src.parent / stem)
        self.guard(dest, contains=False)
        dest.mkdir(parents=True, exist_ok=True)
        root = dest.resolve()

        def safe(name: str) -> Path:
            target = (root / name).resolve()
            if root not in target.parents and target != root:
                raise SkillError(f"archive contains an unsafe path: {name}")
            return target

        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as z:
                for n in z.namelist():
                    safe(n)
                z.extractall(root)
                count = len(z.namelist())
        elif tarfile.is_tarfile(src):
            with tarfile.open(src) as t:
                members = t.getmembers()
                for m in members:
                    safe(m.name)
                    if m.issym() or m.islnk():
                        raise SkillError(f"archive contains a link ({m.name}); refusing")
                t.extractall(root, filter="data")
                count = len(members)
        else:
            raise SkillError("unsupported archive (zip and tar only)")
        return f"Extracted {count} items to {root}"
