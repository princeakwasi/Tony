"""Install, uninstall and list apps on a Mac with Homebrew (brew.sh): the Mac's counterpart of winget.

Apps with a window (VLC, Zoom, Chrome...) are Homebrew "casks" and land in /Applications; command-line programs are
"formulae". Same interface as winget.py: search / installed / pick / install / uninstall -> rows of
{"name", "id", "version", "source"} (source = "cask" or "formula").

A few casks run Apple's installer, which asks for the Mac's password: no program can type it (macOS forbids that on
purpose), so those are reported plainly, with the way to do it in a Terminal window the user can type into.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Callable

PLACES = ("/opt/homebrew/bin/brew", "/usr/local/bin/brew", "/home/linuxbrew/.linuxbrew/bin/brew")
INSTALL_HOMEBREW = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
QUIET = {"HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ENV_HINTS": "1", "NONINTERACTIVE": "1",
         "HOMEBREW_NO_INSTALL_CLEANUP": "1"}


class BrewError(RuntimeError):
    pass


def exe() -> str:
    """Where brew is (Tony started at login doesn't get the Terminal's PATH, so the usual places are checked too)."""
    return shutil.which("brew") or next((p for p in PLACES if os.path.isfile(p)), "")


def available() -> bool:
    return bool(exe())


def run(args: list[str], timeout: float = 1800, runner: Callable | None = None) -> tuple[int, str]:
    runner = runner or subprocess.run
    try:
        p = runner([exe() or "brew", *args], capture_output=True, text=True, timeout=timeout, errors="replace",
                   stdin=subprocess.DEVNULL, env=dict(os.environ, **QUIET))
    except subprocess.TimeoutExpired:
        return 124, "(Homebrew didn't finish in time: usually it's waiting for the Mac's password)"
    except OSError as e:
        return 127, f"Homebrew couldn't start: {e}"
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def _names(out: str) -> list[str]:
    return [t for line in out.splitlines() if line.strip() and not line.startswith(("==>", "Warning", "Error", "If "))
            for t in line.split() if re.fullmatch(r"[\w@+.-]+", t)]


def search(query: str, runner=None) -> list[dict]:
    """Apps (casks) first, then command-line programs (formulae)."""
    rows: list[dict] = []
    for kind in ("cask", "formula"):
        code, out = run(["search", f"--{kind}", query], timeout=120, runner=runner)
        if code == 0:
            rows += [{"name": t, "id": t, "version": "", "source": kind} for t in _names(out)[:15]]
    casks = [r["id"] for r in rows if r["source"] == "cask"][:8]
    if casks:                                            # the real app names ("VLC media player" for vlc)
        code, out = run(["info", "--json=v2", "--cask", *casks], timeout=120, runner=runner)
        try:
            info = {c["token"]: c for c in json.loads(out).get("casks", [])} if code == 0 else {}
        except (ValueError, AttributeError):
            info = {}
        for r in rows:
            c = info.get(r["id"])
            if c:
                r["name"] = (c.get("name") or [r["id"]])[0]
                r["version"] = str(c.get("version") or "")
    return rows


def installed(query: str = "", runner=None) -> list[dict]:
    rows: list[dict] = []
    for kind in ("cask", "formula"):
        code, out = run(["list", f"--{kind}", "--versions"], timeout=120, runner=runner)
        for line in out.splitlines() if code == 0 else []:
            parts = line.split()
            if parts:
                rows.append({"name": parts[0], "id": parts[0], "version": " ".join(parts[1:]), "source": kind})
    q = (query or "").strip().lower()
    return [r for r in rows if q in r["name"].lower()] if q else rows


def pick(query: str, rows: list[dict]) -> dict | None:
    q = re.sub(r"\s+", "-", (query or "").strip().lower())
    plain = (query or "").strip().lower()
    for test in (lambda r: r["id"].lower() == q or r["name"].lower() == plain,
                 lambda r: r["id"].lower().startswith(q) or r["name"].lower().startswith(plain),
                 lambda r: q in r["id"].lower() or plain in r["name"].lower()):
        hit = [r for r in rows if test(r)]
        if hit:
            return ([r for r in hit if r["source"] == "cask"] or hit)[0]   # 'an app' = the one with a window
    return rows[0] if rows else None


def _kind(pkg: dict) -> list[str]:
    return ["--cask"] if pkg.get("source") == "cask" else ["--formula"]


def install(pkg: dict, runner=None) -> tuple[bool, str]:
    code, out = run(["install", *_kind(pkg), pkg["id"]], runner=runner)
    if code == 0 or already(out):
        return True, ("it was already installed" if already(out) else "installed")
    return False, failure(code, out, "install", pkg)


def uninstall(pkg: dict, runner=None) -> tuple[bool, str]:
    code, out = run(["uninstall", *_kind(pkg), pkg["id"]], runner=runner)
    if code == 0:
        return True, "uninstalled"
    return False, failure(code, out, "uninstall", pkg)


def already(out: str) -> bool:
    return bool(re.search(r"already installed|is already an App at|already up-to-date", out, re.I))


def failure(code: int, out: str, what: str, pkg: dict) -> str:
    if code == 124 or re.search(r"sudo|password|a terminal is required", out, re.I):
        return ("it needs the Mac's password, which no program can type (macOS forbids that). Run it with run_shell "
                f"visible=true: brew {what} {' '.join(_kind(pkg))} {pkg['id']} (a Terminal window opens and asks the "
                "user for the password there)")
    if re.search(r"No (available|cask|formula)|not installed", out, re.I):
        return f"Homebrew has no {pkg['id']} to {what}"
    tail = "\n".join(out.splitlines()[-6:])
    return f"Homebrew said: {tail[-400:]}"
