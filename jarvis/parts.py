"""Tony's own parts: the Python packages his setup file (pyproject.toml) lists, and installing one that's missing.

A part can go missing without anyone noticing: a copy of Tony set up by hand (or by an older move) whose Python
environment only had some packages, or an update whose 'pip install' failed on ONE package, which makes pip install
none of them. Then a tool fails with "No module named 'playwright'" and keeps failing.

So Tony checks for himself and installs what's missing into his own Python, ONE package at a time (a package that
can't be installed on this computer doesn't stop the others), and says exactly what pip answered when one fails.
Only packages his own setup file lists are ever installed: a module name taken from an error message is looked up
there, never installed blindly.
"""
from __future__ import annotations

import importlib
import importlib.metadata as md
import importlib.util
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
EXTRAS = ("browser", "voice")          # optional groups whose packages Tony may install when a tool needs one
ALIASES = {"yaml": "pyyaml", "bs4": "beautifulsoup4", "docx": "python-docx", "pil": "pillow", "piper": "piper-tts",
           "dotenv": "python-dotenv", "faster_whisper": "faster-whisper", "kokoro_onnx": "kokoro-onnx"}   # import name -> package name
RETRY_AFTER = 30 * 60                  # a package that failed to install isn't tried again for half an hour
_lock = threading.Lock()
_failed: dict[str, tuple[float, str]] = {}


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", (name or "").strip()).lower()


def _deps_text(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """pyproject.toml -> (dependencies, {extra: [...]}) without needing a TOML library (Python 3.10 has none)."""
    try:
        import tomllib
        d = tomllib.loads(text).get("project") or {}
        return list(d.get("dependencies") or []), dict(d.get("optional-dependencies") or {})
    except ImportError:
        pass
    m = re.search(r"^dependencies\s*=\s*\[(.*?)^\]", text, re.S | re.M)
    deps = re.findall(r"""["']([^"'\n]+)["']""", m.group(1)) if m else []
    extras: dict[str, list[str]] = {}
    sec = re.search(r"^\[project\.optional-dependencies\]\s*\n(.*?)(?=^\[|\Z)", text, re.S | re.M)
    for name, body in re.findall(r"^([\w-]+)\s*=\s*\[(.*?)\]", sec.group(1) if sec else "", re.S | re.M):
        extras[name] = re.findall(r"""["']([^"'\n]+)["']""", body)
    return deps, extras


def requirements(extras: tuple[str, ...] = (), path: Path | None = None) -> list[str]:
    """The packages Tony's setup file lists (main ones, plus the optional groups named)."""
    try:
        deps, opt = _deps_text((path or PYPROJECT).read_text(encoding="utf-8"))
    except OSError:
        return []
    for e in extras:
        deps += opt.get(e, [])
    return list(dict.fromkeys(d.strip() for d in deps if d.strip()))


def name_of(spec: str) -> str:
    return re.split(r"[\s;<>=!~\[]", spec.strip(), maxsplit=1)[0]


def applies(spec: str) -> bool:
    """Is this requirement meant for this computer? ("tzdata; sys_platform == 'win32'" is Windows only)"""
    if ";" not in spec:
        return True
    marker = spec.split(";", 1)[1].strip()
    try:
        from packaging.markers import Marker
        return Marker(marker).evaluate()
    except ImportError:
        pass
    except Exception:
        return True
    env = {"sys_platform": sys.platform, "platform_system": __import__("platform").system(), "os_name": os.name}
    for key, op, val in re.findall(r"(\w+)\s*(==|!=)\s*['\"]([^'\"]*)['\"]", marker):
        if key in env and (env[key] == val) != (op == "=="):
            return False
    return True


def installed(name: str) -> bool:
    try:
        md.distribution(name)
        return True
    except md.PackageNotFoundError:
        return False
    except Exception:
        return True                     # can't tell: never reinstall on a guess


def missing(extras: tuple[str, ...] = (), path: Path | None = None, have: Callable[[str], bool] | None = None) -> list[str]:
    """The listed packages (for this computer) that aren't installed in the Python Tony runs on."""
    have = have or installed
    return [s for s in requirements(extras, path) if applies(s) and not have(name_of(s))]


def package_for(module: str, path: Path | None = None) -> str | None:
    """'playwright' -> 'playwright>=1.40'; 'docx' -> 'python-docx>=1.1'. None unless Tony's setup file lists it."""
    top = (module or "").split(".", 1)[0]
    want = norm(ALIASES.get(top.lower(), top))
    return next((s for s in requirements(EXTRAS, path) if norm(name_of(s)) == want), None)


def _pip_tail(out: str) -> str:
    lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    errs = [ln for ln in lines if re.match(r"(ERROR|error):", ln)] or lines
    return " ".join(errs[-3:])[-400:] or "pip gave no reason"


def install(specs: list[str], runner=None, python: str | None = None, timeout: float = 900) -> tuple[list[str], dict]:
    """Install each package on its own. -> (installed, {spec: why it failed})."""
    runner = runner or subprocess.run
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    done, failed = [], {}
    for spec in specs:
        try:
            p = runner([python or sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        spec], capture_output=True, text=True, timeout=timeout, **kw)
            code, out = p.returncode, (p.stdout or "") + "\n" + (p.stderr or "")
        except subprocess.TimeoutExpired:
            code, out = 1, f"it was still downloading after {timeout / 60:.0f} minutes (slow internet?)"
        except OSError as e:
            code, out = 1, f"pip couldn't start: {e}"
        if code == 0:
            done.append(spec)
            _failed.pop(spec, None)
        else:
            failed[spec] = _pip_tail(out)
            _failed[spec] = (time.time(), failed[spec])
    importlib.invalidate_caches()
    return done, failed


def ensure_module(module: str, runner=None, progress: Callable[[str], None] | None = None,
                  path: Path | None = None) -> tuple[bool, str]:
    """Make `import module` work: install its package (from Tony's own list) if it's missing.
    -> (importable now, what happened in words)."""
    top = (module or "").split(".", 1)[0]
    if importlib.util.find_spec(top) is not None:
        return True, ""
    spec = package_for(top, path)
    if spec is None:
        return False, f"'{top}' isn't one of my parts, so I won't install it on my own"
    with _lock:
        if importlib.util.find_spec(top) is not None:          # another thread just installed it
            return True, f"installed {name_of(spec)}"
        last = _failed.get(spec)
        if last and time.time() - last[0] < RETRY_AFTER:
            return False, f"installing {name_of(spec)} failed a few minutes ago: {last[1]}"
        if progress:
            progress(f"installing a missing part of mine ({name_of(spec)}), about a minute")
        log.warning("part %s is missing: installing %s", top, spec)
        done, failed = install([spec], runner=runner)
    if failed:
        return False, f"I tried to install {name_of(spec)} and pip said: {failed[spec]}"
    ok = importlib.util.find_spec(top) is not None
    return ok, (f"installed {name_of(spec)}" if ok else
                f"installed {name_of(spec)}, but this copy of me still can't load it: restart me")
