"""'Move yourself / all your skills and important files to the Tony folder', and 'where are your files'.

A running program can't move its own files (Windows locks them part-way through), and a Python environment (.venv)
can't be moved at all: it has its old location baked in. So moving Tony means building a complete working copy in the
new folder (a git clone of this one, pointed at GitHub, with its own fresh .venv), pointing the Desktop icon at it and
starting that copy. His personal data (~/.jarvis: memory, keys, settings, Telegram pairing, the skills he wrote) is
shared by every copy and never moves. The old copy is left exactly as it was.

He once improvised a script for this request and failed on a folder name he made up (Tony\\skills); his built-in
skills live inside his code (jarvis/skills), so there was never a separate skills folder to move."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .base import Skill, SkillError, report

TRIGGERS = (r"\b(move|transfer|relocate|put|copy|shift)\b[^.?!\n]{0,60}\b(yourself|your (own )?(files|skills|code|"
            r"install\w*|folder)|(all )?(the |his |your )?skills|important files)\b"
            r"|\bwhere (are|do you keep|is) (all )?your (own )?(files|skills|code|memory|data|folder)\b"
            r"|\b(tony|jarvis)'?s? folder\b")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
ICON = "Tony.lnk"                    # the Desktop icon setup.bat makes
PS_READ = ("$l=$env:TONY_LNK; if(Test-Path -LiteralPath $l){(New-Object -ComObject WScript.Shell)"
           ".CreateShortcut($l).TargetPath}")
PS_WRITE = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:TONY_LNK); $s.TargetPath=$env:TONY_BAT; "
            "$s.WorkingDirectory=$env:TONY_DIR; $s.Description='Start Tony'; $s.Save()")


def _run(cmd, run=subprocess.run, timeout: float = 600, env: dict | None = None) -> tuple[int, str]:
    kw = {"creationflags": NO_WINDOW} if NO_WINDOW else {}
    if env is not None:
        kw["env"] = env
    try:
        p = run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, **kw)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def venv_python(folder: Path) -> Path:
    return folder / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def is_copy(folder: Path) -> bool:
    """A git copy of Tony (made earlier, by hand or by a half-finished move)."""
    return (folder / ".git").exists() and (folder / "jarvis" / "__init__.py").is_file()


def target_folder(folder: str) -> Path:
    """'Tony', 'the Tony folder', '~/Tony', 'C:\\Users\\me\\Tony' -> an absolute folder. Bare names are in home."""
    raw = re.sub(r"^\s*(my|the|your|his)\s+", "", str(folder or "").strip().strip("\"'"), flags=re.I)
    raw = re.sub(r"\s+folder\s*$", "", raw, flags=re.I).strip()
    p = Path(raw).expanduser()
    return (p if p.is_absolute() else Path.home() / p).resolve()


def works(folder: Path, run=subprocess.run) -> bool:
    """This copy's own Python loads this copy's code (a copied .venv still points at the old place)."""
    py = venv_python(folder)
    if not py.is_file():
        return False
    code, out = _run([py, "-I", "-c", "import jarvis; print(jarvis.__file__)"], run, timeout=180)
    try:
        return code == 0 and folder.resolve() in Path(out.strip().splitlines()[-1]).resolve().parents
    except (IndexError, OSError, ValueError):
        return False


def build(root: Path, target: Path, branch: str, run=subprocess.run, python: str | None = None) -> list[str]:
    """Make `target` a complete, working, up-to-date copy of Tony. -> what was done. Raises SkillError."""
    python = python or getattr(sys, "_base_executable", "") or sys.executable
    done: list[str] = []
    if is_copy(target):                                      # a copy is already there: bring it to this version
        if _run(["git", "-C", target, "status", "--porcelain", "--untracked-files=no"], run, 120)[1]:
            raise SkillError(f"the copy already in {target} has files edited by hand, so I left it alone; pick "
                             "another folder, or ask me to put that one in the Recycle Bin first")
        code, out = _run(["git", "-C", target, "fetch", "--quiet", root, branch], run, 600)
        if code:
            raise SkillError(f"couldn't bring the copy in {target} up to date: {out[-300:]}")
        _, theirs = _run(["git", "-C", target, "rev-parse", "HEAD"], run, 60)
        if theirs and _run(["git", "-C", target, "merge-base", "--is-ancestor", theirs, "FETCH_HEAD"], run, 60)[0]:
            raise SkillError(f"the copy already in {target} has changes of its own, so I left it alone; pick another "
                             "folder, or ask me to put that one in the Recycle Bin first")
        code, out = _run(["git", "-C", target, "checkout", "--quiet", "-B", branch, "FETCH_HEAD"], run, 300)
        if code:
            raise SkillError(f"couldn't bring the copy in {target} up to date: {out[-300:]}")
        done.append("brought the copy that was already there up to date")
    else:
        code, out = _run(["git", "clone", "--quiet", "--no-hardlinks", "--branch", branch, root, target], run, 1200)
        if code:
            raise SkillError(f"couldn't copy my code to {target}: {out[-300:]}")
        done.append("copied my code")
    code, origin = _run(["git", "-C", root, "remote", "get-url", "origin"], run, 60)
    if code == 0 and origin:                                 # updates come from GitHub, not from the old copy
        _run(["git", "-C", target, "remote", "set-url", "origin", origin], run, 60)
    if not works(target, run):
        venv = target / ".venv"
        if venv.exists():
            try:                                             # copied from elsewhere: it still runs the old copy
                shutil.rmtree(venv)
            except OSError as e:
                raise SkillError(f"the Python environment in {target} is broken and I couldn't remove it ({e}); is "
                                 "another copy of me running from there?") from e
        code, out = _run([python, "-m", "venv", venv], run, 900)
        if code:
            raise SkillError(f"couldn't create a Python environment in {target}: {out[-300:]}")
        _run([venv_python(target), "-m", "pip", "install", "--quiet", "--upgrade", "pip"], run, 900)
        code, out = _run([venv_python(target), "-m", "pip", "install", "--quiet", "-e", target], run, 2400)
        if code:
            raise SkillError(f"couldn't install my parts into {target} (check the internet): {out[-300:]}")
        if not works(target, run):
            raise SkillError(f"I built a copy in {target}, but it doesn't start; I'm staying where I am")
        done.append("set up its own Python environment")
    else:   # its environment loads my code, but may lack parts (set up by hand, or before a part was added): fill in
        code, out = _run([venv_python(target), "-m", "pip", "install", "--quiet", "-e", target], run, 2400)
        done.append("checked its Python environment has all my parts" if code == 0 else
                    "couldn't install every part into it yet (" + " ".join(out.split())[-160:] + "); it installs "
                    "what's missing by itself once it runs")
    try:
        (target / ".venv" / ".tony_ready").write_text("done\n", encoding="utf-8")   # setup.bat: already installed
    except OSError:
        pass
    return done


def icon_target(run=subprocess.run) -> str:
    """Where the Desktop Tony icon points ('' if there's none, or not on Windows)."""
    if os.name != "nt":
        return ""
    from .blog import desktop_dir
    _, out = _run(["powershell", "-NoProfile", "-Command", PS_READ], run, 60,
                  env=dict(os.environ, TONY_LNK=str(desktop_dir() / ICON)))
    return out.strip().splitlines()[-1].strip() if out.strip() else ""


def point_icon(folder: Path, run=subprocess.run) -> bool:
    if os.name != "nt":
        return False
    from .blog import desktop_dir
    env = dict(os.environ, TONY_LNK=str(desktop_dir() / ICON), TONY_BAT=str(folder / "setup.bat"), TONY_DIR=str(folder))
    code, _ = _run(["powershell", "-NoProfile", "-Command", PS_WRITE], run, 60, env=env)
    return code == 0


class RelocateTony(Skill):
    name = "relocate_yourself"
    description = ("Where your own files are, and moving yourself to another folder. action='where': your install "
                   "folder (your code with ALL your built-in skills) and your personal data folder (memory, keys, "
                   "settings, the skills you wrote). action='move' with folder (e.g. 'Tony' = the Tony folder in the "
                   "user's home): builds a complete working copy of you there, points the Desktop icon at it and "
                   "switches over; your personal data stays where it is on purpose (every copy uses it). Use it for "
                   "'move yourself / all your skills / your important files to <folder>'. Never move your own files "
                   "with file tools, run_shell or run_python.")
    keywords = ("move yourself relocate your files skills important files folder install location where are your "
                "files tony folder transfer")
    triggers = TRIGGERS
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["where", "move"], "default": "where",
                       "description": "where = say where your files are; move = move yourself to `folder`"},
            "folder": {"type": "string",
                       "description": "the folder to move to; a bare name like 'Tony' means that folder in the home folder"},
        },
    }
    runner = staticmethod(subprocess.run)

    # ---- checks ------------------------------------------------------------------------------------------------
    def _paths(self, args: dict) -> tuple[Path, Path, Path]:
        from jarvis import selfguard
        return selfguard.install_root(), selfguard.data_dir(), target_folder(args.get("folder") or "")

    def is_risky(self, args: dict) -> bool:
        if args.get("action") != "move":
            return False
        root, _, target = self._paths(args)
        return target != root

    def precheck(self, args: dict) -> str | None:
        if args.get("action") != "move":
            return None
        if not str(args.get("folder") or "").strip():
            return "say which folder to move to (e.g. folder='Tony')"
        from jarvis import selfguard
        root, data, target = self._paths(args)
        if target == root:
            return None
        if target == data or data in target.parents:
            return f"{target} is your personal data folder; pick a folder of its own (e.g. {Path.home() / 'Tony'})"
        home = Path.home().resolve()
        if any(e == target or e in target.parents for e in selfguard._entries(root)) \
                or (root != home and root in target.parents):
            return f"{target} is inside your current install ({root}); pick a folder outside it"
        if target in root.parents or target == home:
            return f"{target} holds your current install already; pick a folder of its own (e.g. {target / 'Tony'})"
        if not shutil.which("git"):
            return "git isn't installed on this computer, so you can't make a working copy of yourself"
        if not (root / ".git").exists():
            return "this copy of you wasn't installed from GitHub (no .git), so it can't make a copy of itself"
        if target.exists() and not target.is_dir():
            return f"{target} is a file, not a folder"
        try:
            busy = target.is_dir() and any(target.iterdir())
        except OSError as e:
            return f"couldn't look inside {target}: {e}"
        if busy and not is_copy(target):
            return (f"{target} already has other things in it, so don't build a copy of yourself there; ask which new "
                    "or empty folder to use")
        return None

    # ---- run ---------------------------------------------------------------------------------------------------
    def run(self, action: str = "where", folder: str = "") -> str:
        args = {"action": action, "folder": folder}
        root, data, target = self._paths(args)
        if action != "move":
            return self._where(root, data)
        why = self.precheck(args)
        if why:
            raise SkillError(why)
        if target == root:
            return (f"I'm already running from {root}, so nothing needs moving.{self._icon(root)}\n"
                    + self._where(root, data))
        from jarvis import updater
        _, branch = _run(["git", "-C", root, "rev-parse", "--abbrev-ref", "HEAD"], self.runner, 60)
        if not branch or branch == "HEAD" or " " in branch:
            branch = updater.settings(self.ctx.config or {})["branch"]
        build(root, target, branch, run=self.runner)
        version = updater.subject(target) or "the latest version"
        icon = self._icon(target)
        restart = getattr(getattr(self.ctx, "app", None), "restart", None)
        if restart is not None:
            updater.request_relocation(venv_python(target), target)
            threading.Timer(4, restart).start()               # after this reply is delivered
            switch = (f"I'm switching over now: I'll be back in a few seconds, running from {target} (the page "
                      "refreshes by itself).")
        elif os.name == "nt":
            switch = "To switch over, close my window and double-click the Tony icon on your Desktop."
        else:
            switch = f"To switch over, close me and start me from {target} (setup.sh there)."
        home = Path.home().resolve()
        old = (f"The old copy's files in {root} (jarvis, .venv, .git, setup.bat and the rest)" if root == home
               else f"The old copy in {root}")
        return report(
            f"Done. A complete working copy of me ({version}) is now in {target}: my code with all my built-in skills, "
            f"its own Python environment, and updates from GitHub.{icon} Your memory, keys, settings, Telegram pairing "
            f"and the skills I wrote myself stay in {data} on purpose: the new copy uses them exactly as they are, so "
            f"nothing is lost. {switch} {old} is left as it was; after the next full restart, ask me to put it in the "
            "Recycle Bin.")

    def _icon(self, folder: Path) -> str:
        if os.name != "nt":
            return ""
        want = folder / "setup.bat"
        now = icon_target(self.runner)
        if now and Path(now) == want:
            return " The Tony icon on your Desktop starts this copy."
        if point_icon(folder, self.runner):
            return " The Tony icon on your Desktop now starts this copy."
        return f" I couldn't update the Tony icon on your Desktop; start me with {want}."

    def _where(self, root: Path, data: Path) -> str:
        reg = getattr(self.ctx, "registry", None)
        n = len(getattr(reg, "skills", {}) or {}) if reg is not None else 0
        try:
            from .custom import custom_dir
            mine = len([p for p in custom_dir(self.ctx.config or {}).glob("*.py") if not p.name.startswith("_")])
        except OSError:
            mine = 0
        skills = f"all {n} of my skills" if n else "all my built-in skills"
        own = f" and the {mine} skill{'s' if mine != 1 else ''} I wrote myself" if mine else ""
        return (f"My files are in two places:\n"
                f"- My code, with {skills} built in: {root} (the skills are in {root / 'jarvis' / 'skills'}).\n"
                f"- My personal data: {data}: my memory and our conversations, your API keys, your settings, the "
                f"Telegram pairing{own}. It stays there on purpose: every copy of me looks for it there, and updates "
                "never touch it.\n"
                "Both are protected: my file tools and commands won't move, delete or overwrite them. To move me to "
                "another folder, ask me to move myself there.")
