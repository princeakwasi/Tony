"""Self-update: Tony keeps himself on the latest version while he runs.

`jarvis dashboard` runs as a tiny supervisor that starts the real Tony as a child process. The child checks GitHub
every few minutes (and notices a `git pull` you ran yourself). When newer code is there and Tony is idle, it
fast-forwards, then exits with RESTART; the supervisor reinstalls dependencies if they changed and starts the new
version. The browser page notices the new version and refreshes itself.

Safety: only fast-forward updates of the branch you're on; never when you've edited Tony's files yourself (your
changes are left alone and you're told why); never in the middle of a conversation or an approval.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

RESTART = 4                       # child exit code: "I updated, start me again"
DEFAULT_BRANCH = "ccr-bc29123b-wqsgy6"
MARKER = Path("~/.jarvis/update_done.json").expanduser()


def repo_root() -> Path | None:
    root = Path(__file__).resolve().parent.parent
    return root if (root / ".git").exists() else None


def git(root: Path, *args: str, timeout: float = 60) -> tuple[int, str]:
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW: no console flashes
    try:
        p = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=timeout, **kw)
        return p.returncode, (p.stdout or p.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def head(root: Path) -> str:
    code, out = git(root, "rev-parse", "HEAD")
    return out if code == 0 else ""


def subject(root: Path, rev: str = "HEAD") -> str:
    code, out = git(root, "log", "-1", "--format=%s", rev)
    return out if code == 0 else ""


def settings(cfg: dict) -> dict:
    u = cfg.get("updates") or {}
    return {"auto": bool(u.get("auto", True)), "check_minutes": max(1.0, float(u.get("check_minutes", 5) or 5)),
            "branch": os.environ.get("TONY_BRANCH") or u.get("branch") or DEFAULT_BRANCH}


def check_and_apply(root: Path, branch: str) -> dict:
    """Fetch and fast-forward if possible. -> {"updated": bool, "old", "new", "install": bool, "reason"}"""
    old = head(root)
    code, out = git(root, "fetch", "--quiet", "origin", branch, timeout=120)
    if code:
        return {"updated": False, "reason": f"couldn't reach GitHub: {out[:200]}"}
    code, remote = git(root, "rev-parse", "FETCH_HEAD")
    if code or not remote or remote == old:
        return {"updated": False, "reason": "up to date"}
    if git(root, "merge-base", "--is-ancestor", old, remote)[0] != 0:
        return {"updated": False, "reason": "your copy has its own commits; not updating automatically"}
    code, dirty = git(root, "status", "--porcelain", "--untracked-files=no")
    if code or dirty:
        return {"updated": False, "reason": "you've edited Tony's files, so I'm not updating over them: " + dirty[:200]}
    code, out = git(root, "merge", "--ff-only", "--quiet", remote, timeout=120)
    if code:
        return {"updated": False, "reason": f"update failed: {out[:200]}"}
    _, changed = git(root, "diff", "--name-only", old, remote)
    files = changed.splitlines()
    return {"updated": True, "old": old, "new": remote,
            "install": any(f in ("pyproject.toml", "requirements.txt") for f in files)}


class UpdateWatcher:
    """Runs in the child. Calls `restart()` once there's new code on disk and Tony is idle."""

    def __init__(self, root: Path, branch: str, minutes: float, is_idle: Callable[[], bool],
                 restart: Callable[[], None], say: Callable[[str], None] | None = None):
        self.root, self.branch, self.every = root, branch, minutes * 60
        self.is_idle, self.restart, self.say = is_idle, restart, say or (lambda m: None)
        self.running = head(root)            # the version this process loaded
        self._stop = threading.Event()
        self._told = ""

    def poll_once(self) -> bool:
        res = check_and_apply(self.root, self.branch)
        now = head(self.root)
        if res.get("updated") or (now and now != self.running):      # we pulled, or you ran `git pull` yourself
            install = bool(res.get("install"))
            if not res.get("updated"):
                _, changed = git(self.root, "diff", "--name-only", self.running, now)
                install = any(f in ("pyproject.toml", "requirements.txt") for f in changed.splitlines())
            for _ in range(240):                                     # wait (up to ~1h) for a quiet moment
                if self._stop.is_set():
                    return False
                if self.is_idle():
                    break
                time.sleep(15)
            MARKER.parent.mkdir(parents=True, exist_ok=True)
            MARKER.write_text(json.dumps({"from": self.running, "to": now, "install": install,
                                          "subject": subject(self.root, now)}), encoding="utf-8")
            log.info("updated %s -> %s; restarting", self.running[:7], now[:7])
            self.restart()
            return True
        reason = res.get("reason", "")
        if reason.startswith(("you've edited", "your copy")) and reason != self._told:
            self._told = reason
            self.say("I couldn't update myself: " + reason.split(":")[0] + ". Run  git status  to see what changed.")
        return False

    def start(self) -> None:
        def loop():
            while not self._stop.wait(self.every):
                try:
                    if self.poll_once():
                        return
                except Exception:
                    log.exception("update check failed")

        threading.Thread(target=loop, daemon=True, name="updater").start()

    def stop(self) -> None:
        self._stop.set()


def take_marker() -> dict | None:
    """In a freshly started child: what was just installed (and forget it)."""
    try:
        d = json.loads(MARKER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        MARKER.unlink()
    except OSError:
        pass
    return d


def supervise(child_args: list[str]) -> int:
    """`jarvis dashboard`: keep the real Tony running, restarting him after a self-update."""
    env = dict(os.environ, TONY_CHILD="1")
    root = repo_root()
    while True:
        child = subprocess.Popen([sys.executable, "-m", "jarvis", *child_args], env=env)
        while True:
            try:
                code = child.wait()
                break
            except KeyboardInterrupt:   # Ctrl-C reaches Tony too: let him save and close properly
                continue
        if code != RESTART:
            return code
        try:
            pending = json.loads(MARKER.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pending = {}
        if pending.get("install") and root:
            print("Installing Tony's updated dependencies...")
            subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "-e", str(root)])
        if pending:
            print(f"Tony updated himself ({pending.get('subject') or 'latest version'}). Restarting...")
        else:
            print("Restarting Tony...")
        env["TONY_NO_BROWSER"] = "1"   # the page is already open; it refreshes itself
