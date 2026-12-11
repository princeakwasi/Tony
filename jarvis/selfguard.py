"""Tony's own files, and the guard that stops his tools from moving, deleting or overwriting them.

Two places matter (relocate_yourself explains them to the user):
- his install: the folder his running code is in (code and built-in skills, .git, .venv). Moving or deleting a running
  program's files breaks it (Windows refuses half-way through, leaving a broken copy), and a .venv can't be moved at
  all: it has its old location baked in.
- his personal data: ~/.jarvis (memory, API keys, settings, Telegram pairing, the skills he wrote himself). Every copy
  of Tony looks for it there, so it must never move.

He once improvised a script to "move all his skills and important files to the Tony folder" (it failed at step 1, on
a folder name he'd made up; with a different guess it could have moved ~/.jarvis and lost his memory and keys).
Moving himself properly is relocate_yourself's job; file tools, run_shell and run_python are refused here."""
from __future__ import annotations

import os
import re
from pathlib import Path

# what an install of Tony consists of at its top level (plus *.egg-info)
INSTALL_ENTRIES = (".git", ".venv", "venv", "jarvis", "tests", "evals", ".github", "setup.bat", "setup.sh",
                   "setup.command", "pyproject.toml", "config.yaml", "README.md", ".gitignore", ".gitattributes")

DATA_WHY = ("{p} {rel} your personal data folder ({data}: your memory, the user's API keys, settings, Telegram pairing and "
            "the skills you wrote yourself). It must stay exactly where it is: every copy of you looks for it there, and "
            "moving, deleting or overwriting it would leave you with no memory or keys. Nothing in it ever needs "
            "moving. COPYING it is fine: for a backup (cloud, OneDrive, USB, another folder) use backup_memory. To "
            "move yourself to another folder use relocate_yourself")
INSTALL_WHY = ("{p} {rel} your own running install ({root}: your code, built-in skills and the environment you run "
               "in). Moving, deleting or changing it would break you, and your code only changes through updates. To "
               "move yourself to another folder use relocate_yourself (it builds a complete working copy there)")


def install_root() -> Path:
    """The folder the running Tony's code is in."""
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    return Path("~/.jarvis").expanduser().resolve()


def _entries(root: Path) -> list[Path]:
    out = [root / e for e in INSTALL_ENTRIES]
    try:
        out += [p for p in root.glob("*.egg-info")]
    except OSError:
        pass
    return out


def _hits(p: Path, q: Path, contains: bool) -> str:
    """'is' / 'is inside' / (contains) 'holds': moving or deleting a folder moves or deletes what's in it. '' = no."""
    return "is" if p == q else "is inside" if q in p.parents else "holds" if contains and p in q.parents else ""


def reason(path: str | Path, root: Path | None = None, data: Path | None = None, contains: bool = True) -> str | None:
    """Why a tool must not move, delete or write `path`, or None when it's fine. contains=False for a destination
    (moving or writing something INTO the home folder is harmless; moving the home folder itself is not)."""
    try:
        p = Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    root = (root or install_root()).resolve()
    data = (data or data_dir()).resolve()
    rel = _hits(p, data, contains)
    if rel:
        return DATA_WHY.format(p=p, rel=rel, data=data)
    for e in _entries(root):
        rel = _hits(p, e, contains)
        if rel:
            return INSTALL_WHY.format(p=p, rel="is part of" if rel != "holds" else "holds part of", root=root)
    # the install folder itself (moving or deleting it, or a folder holding it), but a new file dropped next to the
    # code is harmless. Installed straight into the home folder: only its own entries (above) are Tony's.
    home = Path.home().resolve()
    if root != home and root.parent != root and (p == root or (contains and p in root.parents)):
        return INSTALL_WHY.format(p=p, rel="is" if p == root else "holds", root=root)
    return None


# ---- commands (run_shell) and scripts (run_python) ---------------------------------------------------------------
_B, _E = r"(?<![\w$-])", r"(?![\w-])"
SHELL_MOVE = re.compile(_B + r"(move-item|rename-item|mi|rni|mv|move|ren|rename|git\s+mv)" + _E, re.I)
SHELL_CHANGE = re.compile(_B + r"(remove-item|set-content|add-content|clear-content|out-file|ri|rm|rmdir|rd|del|erase|"
                          r"robocopy|takeown|icacls|attrib|git\s+(?:clean|rm))" + _E, re.I)
SHELL_COPY = re.compile(_B + r"(copy-item|copy|cpi|cp|xcopy)" + _E, re.I)   # only the destination can be harmed
ROBOCOPY = re.compile(_B + r"robocopy" + _E, re.I)     # robocopy <source> <destination> [files] [options]
ROBO_MOVE = re.compile(r"(?<!\S)/(mov|move)(?!\S)", re.I)       # moves (deletes) the source files
ROBO_PURGE = re.compile(r"(?<!\S)/(mir|purge)(?!\S)", re.I)     # deletes whatever else is in the destination
TOKEN = re.compile(r'"([^"]*)"|\'([^\']*)\'|([^\s"\'|;&<>()]+)')
REDIRECT = re.compile(r">>?\s*(\"[^\"]+\"|[^\s\"&|;<>()]+)")
PY_CHANGE = re.compile(r"shutil\.(move|rmtree)\b|os\.(remove|unlink|rename|renames|replace|rmdir|removedirs|system|"
                       r"popen)\b|send2trash|subprocess|\.(unlink|rmdir|rename|replace|write_text|write_bytes|touch)"
                       r"\s*\(|\bopen\s*\([^)]*['\"][wax]")
PY_STR = re.compile(r"[rRbBuUfF]{0,2}(\"\"\"|'''|\"|')(.*?)\1", re.S)


def _expand(token: str) -> str:
    home = str(Path.home())
    t = re.sub(r"%USERPROFILE%|%HOMEDRIVE%%HOMEPATH%|\$\{env:USERPROFILE\}|\$env:USERPROFILE|\$HOME\b",
               lambda m: home, token, flags=re.I)
    if t == "~" or t.startswith(("~/", "~\\")):
        t = home + t[1:]
    return t


def _is_option(t: str) -> bool:
    return t.startswith("-") or (os.name == "nt" and re.fullmatch(r"/[A-Za-z?]{1,10}(:\S*)?", t) is not None)


def _path_reason(raw: str, cwd: Path, root: Path | None, data: Path | None, contains: bool = True) -> str | None:
    t = _expand(raw.strip().strip("\"'"))
    t = re.split(r"[*?]", t, maxsplit=1)[0]                     # Tony\jarvis\*.py -> Tony\jarvis\
    if not t or _is_option(t) or "://" in t or t.startswith("$"):
        return None
    p = Path(t)
    return reason(p if p.is_absolute() else cwd / p, root, data, contains)


def _tokens(segment: str) -> list[str]:
    return [next(g for g in m.groups() if g is not None) for m in TOKEN.finditer(segment)]


def command_reason(command: str, cwd: Path | None = None, root: Path | None = None,
                   data: Path | None = None) -> str | None:
    """A shell command that would move, delete or overwrite Tony's own files -> why not; else None.
    A safety net under the approval prompt, not a sandbox: it reads the paths the way the shell would (relative ones
    from the folder commands run in)."""
    cwd = cwd or Path.home()
    for seg in re.split(r"&&|\|\||[;&\n]", command or ""):
        for m in REDIRECT.finditer(seg):                 # output written into a file
            why = _path_reason(m.group(1), cwd, root, data, contains=False)
            if why:
                return why
        words = [t for t in _tokens(seg) if not _is_option(t)]
        if ROBOCOPY.search(seg):                        # a copy, unless it moves (/MOV) or mirrors (/MIR, /PURGE)
            toks = [t for t in words if not re.fullmatch(r"/[A-Za-z]{1,10}(:\S*)?", t)]
            at = next((i for i, t in enumerate(toks) if ROBOCOPY.fullmatch(t)), -1)
            src, dst = (toks[at + 1:] + ["", ""])[:2]
            checks = ([(src, True)] if ROBO_MOVE.search(seg) and src else []) \
                + ([(dst, bool(ROBO_PURGE.search(seg)))] if dst else [])
        elif SHELL_CHANGE.search(seg):                    # deletes/overwrites: every path, and what's inside it
            checks = [(t, True) for t in words]
        elif SHELL_MOVE.search(seg):                    # moves: the sources; the destination only if it's inside
            checks = [(t, True) for t in words[:-1]] + [(t, False) for t in words[-1:]]
        elif SHELL_COPY.search(seg):                    # copies: only the destination can be harmed
            checks = [(t, False) for t in words[-1:]]
        else:
            continue
        for t, contains in checks:
            why = _path_reason(t, cwd, root, data, contains)
            if why:
                return why
    return None


def code_reason(code: str, root: Path | None = None, data: Path | None = None) -> str | None:
    """A Python script that moves, deletes or writes files AND names one of Tony's own (relative names count from the
    home folder, as in Path.home() / 'Tony') -> why not; else None."""
    if not PY_CHANGE.search(code or ""):
        return None
    home = Path.home()
    for m in PY_STR.finditer(code):
        s = m.group(2)
        if not s or "\n" in s or len(s) > 400:
            continue
        if re.search(r"(^|[\\/}])\.jarvis([\\/]|$)", s):    # f"{home}/.jarvis", ".jarvis", "~/.jarvis/env"
            d = (data or data_dir())
            return DATA_WHY.format(p=d, rel="is", data=d)
        # a script can't say which path is the source, so only the things themselves (not folders holding them)
        why = _path_reason(s, home, root, data, contains=False)
        if why:
            return why
    return None
