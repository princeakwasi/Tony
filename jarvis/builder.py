"""Tony builds websites, programs, games and tools himself, start to finish: no outside coding tool.

A fixed harness around the AI, the same idea as appbuilder (phone apps):
  1. The model writes the whole project (kind, files, pip packages, entry file, tests) as plain-text file blocks
     (codegen: cut-off answers are continued, unusable ones go to another model; when none can, start_job tries
     again by itself later).
  2. Tony writes it to a project folder and VERIFIES it by really running it:
       website: every local file a page refers to exists, the JavaScript parses (node, when installed), and the page
                loads in a real browser without script errors (when a browser can be started)
       python:  packages install into the project's own .venv, every file compiles, its tests pass (pytest), and the
                program starts without crashing
       webapp:  as python, then the server is started and its pages are fetched (no 5xx, no crash)
  3. Whatever fails goes back to the model with all the files; it returns just the files it changes; repeat (a few
     rounds).
  4. Tony adds a double-click launcher and says where it is, what was checked, and honestly what wasn't.
"Change X in <project>" uses the same loop on the existing files.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from jarvis import codegen

log = logging.getLogger(__name__)

WIN = os.name == "nt"
KINDS = ("website", "python", "webapp")
MAX_FIXES = 5
MAX_FILES, MAX_BYTES = 40, 400_000
TEXT_EXT = {".py", ".html", ".htm", ".css", ".js", ".mjs", ".json", ".md", ".txt", ".svg", ".csv", ".yaml", ".yml",
            ".toml", ".ini", ".cfg", ".xml", ".jinja", ".j2"}
META = ".tony_project.json"
OWN = {META, "build.log"}              # Tony's own files in a project (never sent to the model)


class BuildError(RuntimeError):
    pass


class CodeNotWritten(BuildError):
    """None of the AI models produced a usable project just now (busy, over their limits, or broken answers).
    Usually passes: start_job tries again by itself later."""


def projects_dir(cfg: dict) -> Path:
    d = ((cfg.get("builder") or {}).get("projects_dir") or "").strip()
    return Path(d).expanduser() if d else Path.home() / "Documents" / "Tony Projects"


def folder_name(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9 _-]+", "", name or "").strip().replace(" ", "-")[:50]
    if not s:
        raise BuildError("give the project a short name, e.g. 'Budget Planner'")
    return s


# ---- the AI's part ----------------------------------------------------------------------------------------------

SHAPE = codegen.FORMAT.format(header=(
    "KIND: <website, python or webapp>\n"
    "ENTRY: <the file to open or run: index.html, main.py or app.py>\n"
    "REQUIREMENTS: <pip packages needed besides Python's standard library, comma-separated, or: none>\n"))

ONLY_CHANGED = """Return ONLY the files you change or add, each one complete from its first line to its last (never part
of a file); files you don't return stay as they are. Still write the KIND, ENTRY and REQUIREMENTS lines (ALL the
requirements after your change). To remove a file, write a line  === DELETE FILE: path/of/the/file ==="""

RULES = """Rules:
- Pick the simplest kind that does the job:
  website = static pages (HTML/CSS/JavaScript, no server; games as HTML5 canvas; data kept in localStorage)
  python  = a program, tool or script (command line, or a window with tkinter); entry main.py
  webapp  = pages that need a server (Flask); entry app.py, which must listen on 127.0.0.1 and take its port from
            the PORT environment variable (default 5000), with debug off.
- Complete, working code: no TODOs, no placeholders, no "..." and no pseudo-code. It is run exactly as you write it.
- Everything works offline unless the task needs the internet: no CDN links, no web fonts, no remote images, no API
  keys, no paid services. Draw graphics with CSS/canvas/SVG instead of image files.
- Few, well-known packages only (e.g. flask, requests, pillow, openpyxl). Never invent a package.
- python and webapp: put the logic in functions that can be imported without side effects (guard the start with
  `if __name__ == "__main__":`) and include tests/test_*.py (pytest) for that logic. A program that asks questions
  must not crash when started with no input.
- Include a short README.md: what it does and how to use it.
- Text files only, paths relative to the project, at most 40 files."""

WRITE_PROMPT = """You are building a complete, working project. It will be run and tested exactly as you write it.

What to build: {description}
{kind_line}
""" + RULES + "\n\n" + SHAPE

FIX_PROMPT = """This project doesn't work yet. Fix it.

What it should be: {description}

Current files:
{files}

Problems found when it was run and tested ({stage}):
{errors}

Fix the real cause (don't delete features or tests to hide a problem).
""" + ONLY_CHANGED + "\n\n" + RULES + "\n\n" + SHAPE

CHANGE_PROMPT = """Change this existing, working project as asked. Keep everything else working.

What the project is: {description}

The change wanted: {change}

Current files:
{files}

Update the tests and README for the change too.
""" + ONLY_CHANGED + "\n\n" + RULES + "\n\n" + SHAPE

# asked when no model managed the whole project (too long for one answer, or broken): smaller beats nothing
SMALLER = """

This time keep it SMALL: as few files as will do (a single file if possible), the core features first and extras
left out (they can be added later)."""


def _clean_path(path: str) -> str:
    p = str(path).strip().strip("`'\"").replace("\\", "/").lstrip("/")
    parts = p.split("/")
    if (not p or ".." in parts or any(x.startswith(".") for x in parts) or Path(p).suffix.lower() not in TEXT_EXT
            or p in OWN):
        return ""
    return p


def _accept_project(parsed: codegen.Parsed, base: dict | None = None) -> dict | str:
    """An answer -> the project, or why it can't be used. With `base` (a fix or change), the answer's files replace
    or add to the current ones and DELETE FILE lines remove them."""
    got = {p: c for p, c in ((_clean_path(k), v) for k, v in parsed.files.items()) if p and isinstance(c, str)}
    gone = [p for p in (_clean_path(x) for x in parsed.deleted) if p]
    if not got and not gone:
        return "no usable project files in the answer"
    base = base or {}
    clean = dict(base.get("files") or {})
    clean.update(got)
    for p in gone:
        clean.pop(p, None)
    if not clean:
        return "no usable project files in the answer"
    if len(clean) > MAX_FILES or sum(len(c) for c in clean.values()) > MAX_BYTES:
        return f"too big (more than {MAX_FILES} files or {MAX_BYTES // 1000} kB)"
    meta = parsed.meta
    m = re.match(r"[a-z]+", str(meta.get("kind") or "").strip().strip("`'\"").lower())
    kind = m.group(0) if m and m.group(0) in KINDS else str(base.get("kind") or "")
    if kind not in KINDS:
        kind = "website" if any(p.endswith(".html") for p in clean) and not any(p.endswith(".py") for p in clean) \
            else "python"
    entry = str(meta.get("entry") or "").strip().strip("`'\"").replace("\\", "/").lstrip("/")
    if entry not in clean:
        entry = base.get("entry") if base.get("entry") in clean else \
            next((c for c in ("index.html", "app.py", "main.py") if c in clean), "")
        if not entry:
            return "no file to open or run (index.html, app.py or main.py) in the answer"
    raw = meta.get("requirements")
    if isinstance(raw, str):
        raw = re.split(r"[,\s]+", raw)
    if not isinstance(raw, list):
        raw = list(base.get("requirements") or [])
    reqs = [str(x).strip() for x in raw
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}([<>=!~]=?[0-9a-zA-Z.*]+)?", str(x).strip())]
    reqs = [r for r in dict.fromkeys(reqs) if r.lower() not in ("tkinter", "sqlite3", "json", "os", "sys", "pytest")]
    return {"kind": kind, "entry": entry, "requirements": reqs, "files": clean}


def parse_project(text: str) -> dict | None:
    got = _accept_project(codegen.parse(text or ""))
    return None if isinstance(got, str) else got


def ask_project(router, prompt: str, base: dict | None = None, fallback: str = "",
                say: Callable[[str], None] | None = None) -> dict:
    """The AI's project for `prompt` (whole, or with `base` the changed files merged into it). Different models in
    turn, then `fallback`; raises CodeNotWritten when none of them gave a usable answer."""
    try:
        return codegen.ask(router, prompt, lambda p: _accept_project(p, base), fallback=fallback, say=say)
    except codegen.CodegenError as e:
        raise CodeNotWritten(f"my AI couldn't write the code ({e})") from None


def _files_text(proj: dict, limit: int = 60000, first: str = "") -> str:
    return codegen.files_block(proj["files"], limit=limit, first=first)


# ---- files on disk -------------------------------------------------------------------------------------------------

def read_meta(root: Path) -> dict:
    try:
        return json.loads((root / META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_project(root: Path, proj: dict, name: str, description: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for old in read_meta(root).get("files", []):          # files from the last version that are gone now
        if old not in proj["files"]:
            try:
                (root / old).unlink()
            except OSError:
                pass
    for rel, content in proj["files"].items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (root / META).write_text(json.dumps({"name": name, "description": description, "kind": proj["kind"],
                                         "entry": proj["entry"], "requirements": proj["requirements"],
                                         "files": sorted(proj["files"])}), encoding="utf-8")


def load_project(root: Path) -> dict | None:
    """A project Tony built before, read back from its folder."""
    meta = read_meta(root)
    files = {}
    for rel in meta.get("files", []):
        try:
            files[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    if not files or meta.get("entry") not in files:
        return None
    return {"kind": meta.get("kind", "python"), "entry": meta["entry"], "requirements": meta.get("requirements", []),
            "files": files}


# ---- running things ------------------------------------------------------------------------------------------------

def run(cmd: list, cwd: Path, timeout: float = 600, logf: Path | None = None, env: dict | None = None,
        input_text: str | None = "") -> tuple[int, str]:
    """-> (exit code, output). 124 = still running at the timeout (killed)."""
    kw: dict[str, Any] = {"creationflags": 0x08000000} if WIN else {}
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                           input=input_text, env=env, encoding="utf-8", errors="replace", **kw)
        out, code = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as e:
        so = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        se = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        out, code = so + se, 124
    except OSError as e:
        out, code = f"couldn't run {cmd[0]}: {e}", 127
    if logf:
        try:
            with open(logf, "a", encoding="utf-8", errors="replace") as f:
                f.write(f"\n$ {' '.join(str(c) for c in cmd)}\n{out[-6000:]}\n[exit {code}]\n")
        except OSError:
            pass
    return code, out


def venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if WIN else "bin/python")


def _has_module(py: Path, module: str, root: Path) -> bool:
    return run([py, "-c", f"import {module}"], root, timeout=60)[0] == 0


def prepare_python(root: Path, proj: dict, logf: Path, say: Callable[[str], None]) -> tuple[Path, list[str]]:
    """The Python that runs this project (its own .venv when it needs packages), with packages installed.
    -> (python, problems)"""
    has_tests = any(p.startswith("tests/") and p.endswith(".py") for p in proj["files"])
    need = list(proj["requirements"])
    own = Path(sys.executable)
    if not need and (not has_tests or _has_module(own, "pytest", root)):
        return own, []                                       # nothing to install: Tony's own Python will do
    py = venv_python(root)
    if not py.is_file():
        say("Setting up the project's own Python…")
        code, out = run([own, "-m", "venv", root / ".venv"], root, timeout=600, logf=logf)
        if code or not py.is_file():
            return own, [f"couldn't create the project's Python environment: {out[-300:]}"]
    problems = []
    wanted = need + (["pytest"] if has_tests else [])
    if wanted:
        say("Installing what the project needs…")
        code, out = run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *wanted], root,
                        timeout=1800, logf=logf)
        if code:
            bad = re.findall(r"No matching distribution found for ([\w.\-]+)|Could not find a version that satisfies "
                             r"the requirement ([\w.\-]+)", out)
            names = sorted({x for pair in bad for x in pair if x})
            problems.append(("these packages don't exist or can't be installed: " + ", ".join(names) + ". Use a "
                             "real, well-known package or the standard library instead.") if names
                            else "installing the packages failed:\n" + _tail(out, 12))
    return py, problems


def _tail(text: str, n: int = 25) -> str:
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


def check_python_files(py: Path, root: Path, proj: dict, logf: Path) -> list[str]:
    problems = []
    for rel in sorted(p for p in proj["files"] if p.endswith(".py")):
        code, out = run([py, "-m", "py_compile", rel], root, timeout=120, logf=logf)
        if code:
            problems.append(f"{rel} has a syntax error:\n{_tail(out, 8)}")
    return problems


def run_tests(py: Path, root: Path, proj: dict, logf: Path) -> list[str]:
    if not any(p.startswith("tests/") and p.endswith(".py") for p in proj["files"]):
        return []
    code, out = run([py, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider", "tests"], root,
                    timeout=600, logf=logf, env=_env(root))
    if code in (0, 5):                                       # 5 = no tests collected
        return []
    if code == 124:
        return ["the tests didn't finish in 10 minutes (something waits forever: input(), a loop, a server)"]
    return ["the tests fail:\n" + _tail(out, 40)]


def _env(root: Path, **extra: str) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TONY_SMOKE_TEST"] = "1"
    env.update(extra)
    return env


def smoke_run(py: Path, root: Path, proj: dict, logf: Path, seconds: float = 8) -> list[str]:
    """Start the program for a few seconds. A crash is a problem; still running (a window, a menu) or a clean exit
    is fine, and so is stopping because nobody typed anything."""
    code, out = run([py, proj["entry"]], root, timeout=seconds, logf=logf, env=_env(root))
    if code in (0, 124) or "Traceback (most recent call last)" not in out:
        return []
    if re.search(r"EOFError|KeyboardInterrupt", out) and not re.search(r"(Syntax|Name|Type|Attribute|Import|"
                                                                        r"ModuleNotFound|Value|Key|Index)Error", out):
        return []                                            # it asked a question and got no answer: that's working
    if re.search(r"TclError: (no display|couldn't connect to display)", out):
        return []                                            # a window program on a computer without a screen
    return [f"{proj['entry']} crashes when started:\n" + _tail(out, 25)]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check_webapp(py: Path, root: Path, proj: dict, logf: Path, wait: float = 25) -> list[str]:
    """Start the server, fetch its pages, stop it."""
    import urllib.error
    import urllib.request
    port = free_port()
    kw: dict[str, Any] = {"creationflags": 0x08000000} if WIN else {}
    outf = root / "server-check.log"
    with open(outf, "w", encoding="utf-8", errors="replace") as fh:
        p = subprocess.Popen([str(py), proj["entry"]], cwd=str(root), stdout=fh, stderr=subprocess.STDOUT,
                             env=_env(root, PORT=str(port), FLASK_RUN_PORT=str(port), FLASK_DEBUG="0"), **kw)
        problems: list[str] = []
        try:
            end = time.time() + wait
            up = False
            while time.time() < end and p.poll() is None:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        up = True
                        break
                except OSError:
                    time.sleep(0.4)
            if not up:
                problems.append(f"the server ({proj['entry']}) didn't start listening on 127.0.0.1 port {port} "
                                "(it must take its port from the PORT environment variable)")
            else:
                paths = ["/"] + sorted(set(re.findall(r"""route\(\s*["'](/[\w/-]*)["']""",
                                                      "\n".join(proj["files"].values()))) - {"/"})[:6]
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                for path in paths:
                    try:
                        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=15) as r:
                            status = r.status
                    except urllib.error.HTTPError as e:
                        status = e.code
                    except Exception as e:
                        problems.append(f"the page {path} couldn't be fetched: {e}")
                        continue
                    if status >= 500:
                        problems.append(f"the page {path} answers with an error ({status})")
        finally:
            p.terminate()
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
    try:
        out = outf.read_text(encoding="utf-8", errors="replace")
        outf.unlink()
    except OSError:
        out = ""
    with open(logf, "a", encoding="utf-8", errors="replace") as f:
        f.write(f"\n$ (server check) {proj['entry']}\n{out[-4000:]}\n")
    if problems and out.strip():
        problems.append("the server printed:\n" + _tail(out, 25))
    elif "Traceback (most recent call last)" in out:
        problems.append("the server ran but logged an error:\n" + _tail(out, 25))
    return problems


# ---- websites ----------------------------------------------------------------------------------------------------

def check_site_files(root: Path, proj: dict) -> list[str]:
    """Every local file a page points to must be there (the commonest way a generated site is broken)."""
    from bs4 import BeautifulSoup
    problems = []
    pages = [p for p in proj["files"] if p.lower().endswith((".html", ".htm"))]
    if not pages:
        return ["a website needs at least index.html"]
    for page in pages:
        soup = BeautifulSoup(proj["files"][page], "html.parser")
        refs = [(t.get("src") or t.get("href") or "") for t in soup.find_all(["script", "link", "img", "a", "source",
                                                                              "audio", "video", "iframe"])]
        for ref in refs:
            ref = ref.strip()
            if not ref or re.match(r"^(#|[a-z][a-z0-9+.-]*:|//)", ref, re.I):
                if re.match(r"^(https?:)?//", ref, re.I) and not page_is_link(soup, ref):
                    problems.append(f"{page} loads {ref[:80]} from the internet; include it in the project instead "
                                    "(it must work offline)")
                continue
            target = (Path(page).parent / ref.split("#")[0].split("?")[0]).as_posix()
            target = os.path.normpath(target).replace("\\", "/")
            if target.startswith(".."):
                continue
            if target not in proj["files"] and not (root / target).exists():
                problems.append(f"{page} refers to '{ref}', but that file isn't in the project")
    return list(dict.fromkeys(problems))


def page_is_link(soup, ref: str) -> bool:
    """An <a href> to another site is fine; a script/style/image from the internet is not."""
    return any(a.get("href", "").strip() == ref for a in soup.find_all("a"))


def check_js_syntax(root: Path, proj: dict, logf: Path) -> list[str]:
    node = shutil.which("node")
    if not node:
        return []
    problems = []
    for rel in sorted(p for p in proj["files"] if p.endswith(".js")):
        code, out = run([node, "--check", rel], root, timeout=60, logf=logf)
        if code:
            problems.append(f"{rel} has a JavaScript syntax error:\n{_tail(out, 8)}")
    return problems


def check_in_browser(root: Path, proj: dict) -> tuple[list[str], bool]:
    """Open each page in a real (hidden) browser and collect script errors. -> (problems, was it checked?)"""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return [], False
    problems: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = None
            for opts in ({}, {"channel": "msedge"}, {"channel": "chrome"}):
                try:
                    browser = pw.chromium.launch(headless=True, **opts)
                    break
                except Exception:
                    continue
            if browser is None:
                return [], False
            try:
                for rel in [p for p in proj["files"] if p.lower().endswith((".html", ".htm"))][:8]:
                    page = browser.new_page()
                    errs: list[str] = []

                    def on_console(m, errs=errs):
                        if m.type == "error":
                            errs.append(m.text)

                    def on_error(e, errs=errs):
                        errs.append(str(e))
                    page.on("console", on_console)
                    page.on("pageerror", on_error)
                    page.goto((root / rel).resolve().as_uri(), wait_until="load", timeout=30000)
                    page.wait_for_timeout(1500)
                    for e in list(dict.fromkeys(errs))[:6]:
                        if "favicon" not in e.lower():
                            problems.append(f"{rel} has a script error in the browser: {e[:300]}")
                    page.close()
            finally:
                browser.close()
    except Exception as e:
        log.warning("browser check skipped: %s", e)
        return [], False
    return problems, True


# ---- verify, launchers ---------------------------------------------------------------------------------------------

def verify(root: Path, proj: dict, logf: Path, say: Callable[[str], None]) -> tuple[list[str], str, list[str]]:
    """-> (problems, the stage that found them, what was checked in words)"""
    checked: list[str] = []
    if proj["kind"] == "website":
        say("Checking the pages…")
        problems = check_site_files(root, proj)
        checked.append("every file the pages use is there")
        if not problems:
            problems = check_js_syntax(root, proj, logf)
            if shutil.which("node"):
                checked.append("the JavaScript is valid")
        if not problems:
            problems, did = check_in_browser(root, proj)
            checked.append("the pages open in a browser with no script errors" if did else
                           "NOT opened in a browser (none could be started here)")
        return problems, "checking the pages", checked
    py, problems = prepare_python(root, proj, logf, say)
    if problems:
        return problems, "installing packages", checked
    say("Checking the code…")
    problems = check_python_files(py, root, proj, logf)
    checked.append("the code is valid Python")
    if problems:
        return problems, "compiling", checked
    if any(p.startswith("tests/") for p in proj["files"]):
        say("Running its tests…")
        problems = run_tests(py, root, proj, logf)
        if problems:
            return problems, "running the tests", checked
        checked.append("its tests pass")
    say("Starting it to see that it runs…")
    if proj["kind"] == "webapp":
        problems = check_webapp(py, root, proj, logf)
        checked.append("the server starts and its pages load")
    else:
        problems = smoke_run(py, root, proj, logf)
        checked.append("it starts without crashing")
    return problems, "running it", checked


def make_launcher(root: Path, proj: dict, name: str) -> str:
    """A double-click starter in the project folder. -> how to start it, in words."""
    py = venv_python(root)
    pyrel = (".venv\\Scripts\\python.exe" if WIN else ".venv/bin/python") if py.is_file() else ("python" if WIN else "python3")
    entry = proj["entry"]
    if proj["kind"] == "website":
        return f"open {root / entry} (double-click it: it opens in your browser)"
    if WIN:
        f = root / f"Start {folder_name(name)}.bat"
        if proj["kind"] == "webapp":
            body = (f'@echo off\r\ncd /d "%~dp0"\r\nstart "" http://127.0.0.1:5000\r\n{pyrel} {entry}\r\npause\r\n')
        else:
            body = f'@echo off\r\ncd /d "%~dp0"\r\n{pyrel} {entry} %*\r\npause\r\n'
        f.write_text(body, encoding="utf-8")
    else:
        f = root / "start.sh"
        opener = "(sleep 2; (xdg-open http://127.0.0.1:5000 || open http://127.0.0.1:5000) >/dev/null 2>&1) &\n" \
            if proj["kind"] == "webapp" else ""
        f.write_text(f'#!/bin/sh\ncd "$(dirname "$0")"\n{opener}{pyrel} {entry} "$@"\n', encoding="utf-8")
        try:
            f.chmod(0o755)
        except OSError:
            pass
    extra = " (then it opens at http://127.0.0.1:5000 in your browser)" if proj["kind"] == "webapp" else ""
    return f"double-click {f}{extra}"


def make_exe(root: Path, proj: dict, name: str, logf: Path, say: Callable[[str], None], dest_dir: Path) -> str:
    """One .exe (or app file on other systems) anyone can run without Python. -> its path, or '' if it failed."""
    if proj["kind"] != "python":
        return ""
    py = venv_python(root)
    if not py.is_file():
        code, out = run([sys.executable, "-m", "venv", root / ".venv"], root, timeout=600, logf=logf)
        if code or not py.is_file():
            return ""
    say("Packing it into one file anyone can run (several minutes)…")
    code, _ = run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "pyinstaller",
                   *proj["requirements"]], root, timeout=1800, logf=logf)
    if code:
        return ""
    windowed = ["--windowed"] if re.search(r"\b(tkinter|pygame|PyQt|PySide)\b", "\n".join(proj["files"].values())) else []
    code, _ = run([py, "-m", "PyInstaller", "--onefile", "--noconfirm", "--clean", "--name", folder_name(name),
                   *windowed, proj["entry"]], root, timeout=3600, logf=logf)
    built = root / "dist" / (folder_name(name) + (".exe" if WIN else ""))
    if code or not built.is_file():
        return ""
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / built.name
        shutil.copy(built, dest)
        return str(dest)
    except OSError:
        return str(built)


# ---- one build, start to finish ------------------------------------------------------------------------------------

def build_project(name: str, description: str, router, cfg: dict, say: Callable[[str], None] = print,
                  kind: str = "", change: str = "", exe: bool = False, desktop: Path | None = None) -> dict:
    """-> {"ok", "project", "kind", "entry", "rounds", "note", "checked", "start", "exe", "log"}"""
    root = projects_dir(cfg) / folder_name(name)
    root.mkdir(parents=True, exist_ok=True)
    logf = root / "build.log"
    old = load_project(root)
    meta = read_meta(root)
    description = (description or "").strip() or meta.get("description", "")
    if not description:
        raise BuildError("say what to build: what it does, screen by screen or step by step")
    logf.write_text(f"Build of '{name}' started {time.strftime('%Y-%m-%d %H:%M')}\n{description}\n"
                    + (f"Change: {change}\n" if change else ""), encoding="utf-8")
    t0 = time.time()
    if change and old:
        say("Making the change…")
        proj = ask_project(router, CHANGE_PROMPT.format(description=description, change=change,
                                                        files=_files_text(old, first=change)), base=old, say=say)
        description = f"{description}\nAlso: {change}"
    elif old and meta.get("description", "").strip() == description:
        say("Carrying on with what I wrote last time…")
        proj = old
    else:
        if change and not old:
            description = f"{description}\n{change}"
        say("Writing the code…")
        kind_line = f"It must be a {kind}." if kind in KINDS else ""
        whole = WRITE_PROMPT.format(description=description, kind_line=kind_line)
        proj = ask_project(router, whole, fallback=whole + SMALLER, say=say)
    rounds, problems, stage, checked = 0, [], "", []
    for attempt in range(MAX_FIXES + 1):
        write_project(root, proj, name, description)
        problems, stage, checked = verify(root, proj, logf, say)
        if not problems:
            break
        if attempt == MAX_FIXES:
            break
        rounds += 1
        say(f"Found {len(problems)} problem(s) while {stage}; fixing (round {rounds})…")
        log.info("project %s: %s: %s", name, stage, problems[0][:200])
        try:
            errors = "\n".join(problems)[:6000]
            proj = ask_project(router, FIX_PROMPT.format(description=description, files=_files_text(proj, first=errors),
                                                         stage=stage, errors=errors), base=proj, say=say)
        except BuildError as e:
            problems.append(f"(and my AI couldn't produce a fix: {e})")
            break
    res = {"ok": not problems, "project": str(root), "kind": proj["kind"], "entry": proj["entry"], "rounds": rounds,
           "checked": checked, "log": str(logf), "exe": "", "start": "",
           "note": f"done in {max(1, round((time.time() - t0) / 60))} minute(s)"}
    if problems:
        res["note"] = (f"it still isn't right after {rounds} repair round(s). What's wrong ({stage}):\n"
                       + "\n".join(problems)[:900])
        return res
    res["start"] = make_launcher(root, proj, name)
    if exe:
        res["exe"] = make_exe(root, proj, name, logf, say, desktop or _desktop())
        if not res["exe"] and proj["kind"] == "python":
            res["exe_note"] = "I couldn't pack it into a single .exe this time; the program itself works"
    return res


def _desktop() -> Path:
    try:
        from jarvis.skills.blog import desktop_dir
        return desktop_dir()
    except Exception:
        return Path.home() / "Desktop"


def result_message(name: str, res: dict) -> str:
    what = {"website": "website", "python": "program", "webapp": "web app"}.get(res.get("kind", ""), "project")
    if res["ok"]:
        fixes = f" I fixed it {res['rounds']} time(s) along the way." if res.get("rounds") else ""
        exe = (f"\nA single file anyone can run: {res['exe']}" if res.get("exe")
               else (f"\n({res['exe_note']}.)" if res.get("exe_note") else ""))
        return (f"🛠 '{name}' is built and working: a {what} in {res['project']}.\nTo use it: {res['start']}.\n"
                f"What I checked: {'; '.join(res['checked'])}.{fixes}{exe}\n"
                f"Want something different? Tell me the change ('in {name}, add …') and I'll do it.")
    return (f"🛠 I couldn't finish '{name}': {res['note']}\nThe code so far is in {res['project']} (log: {res['log']}). "
            f"Say 'build {name} again' and I'll keep working on it, or tell me what to simplify.")


# ---- background jobs ---------------------------------------------------------------------------------------------------

JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def start_job(name: str, description: str, router, cfg: dict, notify: Callable[[str], None], **kw) -> dict:
    with _LOCK:
        running = next((j for j in JOBS.values() if j["status"] == "running"), None)
        if running:
            raise BuildError(f"I'm already building '{running['name']}' ({running['stage']}); one at a time")
        job = {"name": name, "status": "running", "stage": "starting", "started": time.time(), "result": None}
        JOBS[folder_name(name)] = job

    def work() -> None:
        def say(msg: str) -> None:
            job["stage"] = msg
        try:
            res = codegen.retrying(lambda: build_project(name, description, router, cfg, say=say, **kw),
                                   CodeNotWritten, name, say, notify, "🛠")
            job["result"], job["status"] = res, "done" if res["ok"] else "failed"
            notify(result_message(name, res))
        except CodeNotWritten as e:
            job["status"], job["result"] = "failed", {"ok": False, "note": str(e)}
            notify(codegen.gave_up_message(name, e, "🛠"))
        except Exception as e:
            log.exception("project build failed")
            job["status"], job["result"] = "failed", {"ok": False, "note": str(e)}
            notify(f"🛠 The build of '{name}' stopped: {e}")

    threading.Thread(target=work, daemon=True, name="project-build").start()
    return job


def job_status() -> str:
    rows = []
    for j in JOBS.values():
        mins = (time.time() - j["started"]) / 60
        if j["status"] == "running":
            rows.append(f"'{j['name']}': building for {mins:.0f} min — {j['stage']}")
        elif j["status"] == "done":
            rows.append(f"'{j['name']}': built — {j['result']['project']}")
        else:
            rows.append(f"'{j['name']}': not finished — {str((j['result'] or {}).get('note', ''))[:300]}")
    return "\n".join(rows)


def list_projects(cfg: dict) -> list[dict]:
    out = []
    d = projects_dir(cfg)
    if d.is_dir():
        for p in sorted(d.iterdir()):
            m = read_meta(p)
            if m:
                out.append({"name": m.get("name", p.name), "kind": m.get("kind", ""), "folder": str(p),
                            "description": m.get("description", "")[:120]})
    return out
