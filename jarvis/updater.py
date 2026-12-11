"""Self-update: Tony keeps himself on the latest version while he runs.

`jarvis dashboard` runs as a tiny supervisor that starts the real Tony as a child process. The child checks GitHub
every few minutes (and notices a `git pull` you ran yourself). When newer code is there and Tony is idle, it
fast-forwards, then exits with RESTART; the supervisor reinstalls dependencies if they changed and starts the new
version. The browser page notices the new version and refreshes itself.

Safety: only fast-forward updates of the branch you're on; never in the middle of a conversation or an approval.
If Tony's files were edited on this computer (usually settings typed into config.yaml, as older instructions said),
the update isn't blocked any more: settings edited in config.yaml move to ~/.jarvis/config.yaml (your personal
settings, which updates never touch), every edited file is copied to ~/.jarvis/local-edits/<time>/ (plus a git
stash), and the user is told exactly what was moved and where the copies are. updates.local_edits: stop restores the
old behaviour (refuse to update).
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
            "branch": os.environ.get("TONY_BRANCH") or u.get("branch") or DEFAULT_BRANCH,
            "local_edits": str(u.get("local_edits", "set_aside")).lower(),
            "require_tests": bool(u.get("require_tests", True))}


# ---- edits made on this computer ---------------------------------------------------------------------------------
GIT_ID = ("-c", "user.name=Tony", "-c", "user.email=tony@localhost")   # stash works without a git identity set up
SET_ASIDE_NOTE = Path("~/.jarvis/update_set_aside.json").expanduser()


def dirty_files(root: Path) -> list[str]:
    code, out = git(root, "status", "--porcelain", "--untracked-files=no")
    if code:
        return []
    files = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)      # "M tool.py", "MM a b.py" (git()'s output is stripped)
        if len(parts) != 2:
            continue
        path = parts[1].strip()
        if " -> " in path:                       # a rename: the new name
            path = path.split(" -> ", 1)[1]
        files.append(path.strip('"'))
    return files


def _leaves(d, prefix=()):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _leaves(v, prefix + (str(k),))
    else:
        yield prefix, d


def _get(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return _MISSING
        d = d[k]
    return d


_MISSING = object()


def migrate_config_edits(base_text: str, edited_text: str) -> list[str]:
    """Settings changed in config.yaml (vs the version it was edited from) -> written into ~/.jarvis/config.yaml,
    unless that file already sets them. -> the setting names moved ("blog.blogger_blog_id", ...)."""
    import yaml

    from jarvis.config import user_config_path
    try:
        base = yaml.safe_load(base_text) or {}
        edited = yaml.safe_load(edited_text) or {}
    except yaml.YAMLError:
        return []
    if not isinstance(base, dict) or not isinstance(edited, dict):
        return []
    up = user_config_path()
    try:
        mine = (yaml.safe_load(up.read_text(encoding="utf-8")) or {}) if up.is_file() else {}
    except (OSError, yaml.YAMLError):
        return []
    moved = []
    for path, value in _leaves(edited):
        if not path or _get(base, path) == value or _get(mine, path) is not _MISSING:
            continue
        node = mine
        for k in path[:-1]:
            if not isinstance(node.get(k), dict):
                node[k] = {}
            node = node[k]
        node[path[-1]] = value
        moved.append(".".join(path))
    if moved:
        up.parent.mkdir(parents=True, exist_ok=True)
        up.write_text(yaml.safe_dump(mine, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return moved


def set_aside_local_edits(root: Path, files: list[str]) -> dict:
    """Keep the user's edits safe and get the folder back to exactly Tony's version, so the update can go ahead.
    -> {"ok", "files", "copies", "settings": [moved setting names], "reason"}"""
    import datetime as dt
    import shutil

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    copies = Path("~/.jarvis/local-edits").expanduser() / stamp
    try:
        copies.mkdir(parents=True, exist_ok=True)
        _, diff = git(root, "diff", "HEAD")
        (copies / "changes.diff").write_text(diff + "\n", encoding="utf-8")
        for f in files:
            src = root / f
            if src.is_file():
                dst = copies / f
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    except OSError as e:
        return {"ok": False, "reason": f"couldn't save a copy of your edits first ({e}), so I left them alone"}
    moved: list[str] = []
    if "config.yaml" in files:
        code, base = git(root, "show", "HEAD:config.yaml")
        try:
            edited = (root / "config.yaml").read_text(encoding="utf-8")
        except OSError:
            edited = ""
        if code == 0 and edited:
            moved = migrate_config_edits(base, edited)
    code, out = git(root, *GIT_ID, "stash", "push", "-m", f"Tony update {stamp}: your edits (copies in {copies})")
    if code or dirty_files(root):
        code2, out2 = git(root, "checkout", "--", *files)
        if code2 or dirty_files(root):
            return {"ok": False, "reason": f"couldn't put the edited files aside ({(out2 or out)[:150]}); your edits are "
                                          f"untouched, and copied to {copies}"}
    note = {"files": files, "copies": str(copies), "settings": moved}
    try:
        SET_ASIDE_NOTE.parent.mkdir(parents=True, exist_ok=True)
        SET_ASIDE_NOTE.write_text(json.dumps(note), encoding="utf-8")
    except OSError:
        pass
    return {"ok": True, **note}


def set_aside_words(note: dict) -> str:
    """Plain words for the user about edits that were put aside for an update."""
    if not note or not note.get("files"):
        return ""
    files = ", ".join(note["files"][:6]) + (" and more" if len(note["files"]) > 6 else "")
    moved = note.get("settings") or []
    out = f"Some of my files had been edited on this computer ({files}). "
    if moved:
        out += ("I moved your settings from config.yaml into your personal settings file (~/.jarvis/config.yaml), so "
                "they keep working and no update can clash with them again: " + ", ".join(moved[:8])
                + (" and more" if len(moved) > 8 else "") + ". ")
    others = [f for f in note["files"] if f != "config.yaml"]
    if others or not moved:
        out += f"A copy of everything that was edited is in {note.get('copies')}. "
    return out.strip()


def take_set_aside_note() -> dict:
    try:
        d = json.loads(SET_ASIDE_NOTE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    try:
        SET_ASIDE_NOTE.unlink()
    except OSError:
        pass
    return d


MIGRATED = "migrated_stashes.json"


def migrate_stashed_configs(root: Path | None = None) -> list[str]:
    """Settings that were in config.yaml when the folder was stashed by hand (the one-time way past the old updater):
    moved into ~/.jarvis/config.yaml once per stash. -> the setting names moved."""
    from jarvis.config import user_config_path
    root = root or repo_root()
    if root is None:
        return []
    code, out = git(root, "stash", "list", "--format=%H")
    if code or not out.strip():
        return []
    done_path = user_config_path().parent / MIGRATED
    try:
        done = set(json.loads(done_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        done = set()
    moved: list[str] = []
    for h in reversed(out.split()):                       # oldest first: newer edits win
        if h in done:
            continue
        done.add(h)
        c1, edited = git(root, "show", f"{h}:config.yaml")
        c2, base = git(root, "show", f"{h}^1:config.yaml")
        if c1 == 0 and c2 == 0 and edited != base:
            moved += migrate_config_edits(base, edited)
    try:
        done_path.parent.mkdir(parents=True, exist_ok=True)
        done_path.write_text(json.dumps(sorted(done)), encoding="utf-8")
        if moved:                                         # told at the next start of the dashboard / Telegram
            SET_ASIDE_NOTE.parent.mkdir(parents=True, exist_ok=True)
            SET_ASIDE_NOTE.write_text(json.dumps({"files": ["config.yaml"], "settings": moved,
                                                  "copies": "git stash (git stash list)"}), encoding="utf-8")
    except OSError:
        pass
    return moved


WORKFLOW = ".github/workflows/tests.yml"
TESTS_WAIT = 45 * 60              # how long a new version may wait for its tests before it's installed anyway


def repo_slug(root: Path) -> str:
    """'owner/name' of the GitHub repo this copy came from ('' if it isn't on GitHub)."""
    import re
    code, url = git(root, "remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url or "") if code == 0 else None
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def tests_state(root: Path, sha: str, fetch=None, now: float | None = None) -> str:
    """What GitHub's automatic tests say about a version: 'passed' | 'failed' | 'running' | 'unknown'.
    'unknown' (no tests set up, GitHub unreachable, a private repo without a token) never blocks an update."""
    slug = repo_slug(root)
    if not slug or not sha:
        return "unknown"
    has_tests = git(root, "cat-file", "-e", f"{sha}:{WORKFLOW}")[0] == 0
    if not has_tests:
        return "unknown"
    if fetch is None:
        def fetch(url: str) -> dict:
            import httpx
            headers = {"Accept": "application/vnd.github+json", "User-Agent": "tony-updater"}
            if os.environ.get("GITHUB_TOKEN"):
                headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
            r = httpx.get(url, headers=headers, timeout=20, follow_redirects=True)   # the repo may have been renamed
            r.raise_for_status()
            return r.json()
    try:
        runs = fetch(f"https://api.github.com/repos/{slug}/commits/{sha}/check-runs").get("check_runs") or []
    except Exception as e:
        log.info("couldn't read the test result for %s: %s", sha[:10], e)
        return "unknown"
    _, when = git(root, "show", "-s", "--format=%ct", sha)
    age = (now or time.time()) - float(when or 0) if (when or "").strip().isdigit() else TESTS_WAIT + 1
    if not runs:                                   # just pushed: the tests haven't started yet
        return "running" if age < 20 * 60 else "unknown"
    if any(r.get("conclusion") in ("failure", "timed_out", "cancelled", "startup_failure") for r in runs):
        return "failed"
    if any(r.get("status") != "completed" for r in runs):
        return "running" if age < TESTS_WAIT else "unknown"
    return "passed"


def newest_tested(root: Path, branch: str) -> str:
    """The newest version GitHub's tests PASSED: after a green run the workflow moves the branch 'tested/<branch>' to
    that version. Read with plain git, so it also works for a private repo with no API token. '' if there is none."""
    ref = f"refs/remotes/origin/tested/{branch}"
    code, _ = git(root, "fetch", "--quiet", "origin", f"+refs/heads/tested/{branch}:{ref}", timeout=120)
    if code:
        return ""
    code, sha = git(root, "rev-parse", "--verify", "--quiet", ref)
    return sha.strip() if code == 0 else ""


def _is_ancestor(root: Path, a: str, b: str) -> bool:
    return bool(a and b) and git(root, "merge-base", "--is-ancestor", a, b)[0] == 0


def choose_version(root: Path, branch: str, old: str, remote: str) -> dict:
    """Which version may be installed, given GitHub's automatic tests. -> {"target": sha or "", "reason", "tests"}
    Never blocks when no tests are set up for that version."""
    if git(root, "cat-file", "-e", f"{remote}:{WORKFLOW}")[0] != 0:
        return {"target": remote, "tests": "unknown", "reason": ""}
    tested = newest_tested(root, branch)
    state = "passed" if tested and tested == remote else tests_state(root, remote)
    if state == "passed":
        return {"target": remote, "tests": state, "reason": ""}
    if tested and tested != old and _is_ancestor(root, old, tested) and _is_ancestor(root, tested, remote):
        return {"target": tested, "tests": "held back", "reason": ""}      # the newest one that DID pass
    name = subject(root, remote) or remote[:10]
    if state == "failed":
        return {"target": "", "tests": state,
                "reason": f"the new version ({name}) FAILED its automatic tests, so I'm staying on the version that "
                          "works until a fixed one arrives"}
    if state == "unknown" and tested:                 # tests are in use here, but this version has no pass mark yet
        _, when = git(root, "show", "-s", "--format=%ct", remote)
        young = (when or "").strip().isdigit() and time.time() - float(when) < TESTS_WAIT
        if not young:
            return {"target": "", "tests": "not passed",
                    "reason": f"the newest version ({name}) hasn't passed its automatic tests, so I'm staying on the "
                              "newest one that did"}
        state = "running"
    if state == "running":
        return {"target": "", "tests": state,
                "reason": "a new version is there, but its automatic tests are still running; I'll install it when "
                          "they pass"}
    return {"target": remote, "tests": state, "reason": ""}


def check_and_apply(root: Path, branch: str, local_edits: str = "set_aside", require_tests: bool = True) -> dict:
    """Fetch and fast-forward if possible. -> {"updated": bool, "old", "new", "install": bool, "reason",
    "set_aside": {...} when edits made on this computer were put aside first}"""
    old = head(root)
    code, out = git(root, "fetch", "--quiet", "origin", branch, timeout=120)
    if code:
        return {"updated": False, "reason": f"couldn't reach GitHub: {out[:200]}"}
    code, remote = git(root, "rev-parse", "FETCH_HEAD")
    if code or not remote or remote == old:
        return {"updated": False, "reason": "up to date"}
    if git(root, "merge-base", "--is-ancestor", old, remote)[0] != 0:
        return {"updated": False, "reason": "your copy has its own commits; not updating automatically"}
    target = remote
    if require_tests:
        pick = choose_version(root, branch, old, remote)
        if not pick["target"]:
            return {"updated": False, "tests": pick["tests"], "reason": pick["reason"]}
        target = pick["target"]
    files = dirty_files(root)
    aside: dict = {}
    if files:
        if local_edits == "stop":
            return {"updated": False, "reason": "you've edited Tony's files, so I'm not updating over them: "
                                                + ", ".join(files[:8])}
        aside = set_aside_local_edits(root, files)
        if not aside.get("ok"):
            return {"updated": False, "reason": "some of my files were edited on this computer and " + aside["reason"]}
    code, out = git(root, "merge", "--ff-only", "--quiet", target, timeout=120)
    if code:
        return {"updated": False, "reason": f"update failed: {out[:200]}"}
    _, changed = git(root, "diff", "--name-only", old, target)
    return {"updated": True, "old": old, "new": target, "set_aside": aside, "held_back": target != remote,
            "install": any(f in ("pyproject.toml", "requirements.txt") for f in changed.splitlines())}


class UpdateWatcher:
    """Runs in the child. Calls `restart()` once there's new code on disk and Tony is idle."""

    def __init__(self, root: Path, branch: str, minutes: float, is_idle: Callable[[], bool],
                 restart: Callable[[], None], say: Callable[[str], None] | None = None, local_edits: str = "set_aside"):
        self.root, self.branch, self.every, self.local_edits = root, branch, minutes * 60, local_edits
        self.is_idle, self.restart, self.say = is_idle, restart, say or (lambda m: None)
        self.running = head(root)            # the version this process loaded
        self._stop = threading.Event()
        self._told = ""

    def poll_once(self) -> bool:
        res = check_and_apply(self.root, self.branch, self.local_edits,
                              require_tests=getattr(self, "require_tests", True))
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
        if reason.startswith(("you've edited", "your copy", "some of my files", "the new version", "the newest version")) and reason != self._told:
            self._told = reason
            self.say("I couldn't update myself: " + reason + ".")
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


RELOCATE = Path("~/.jarvis/relocate.json").expanduser()


def request_relocation(python: str | Path, root: str | Path) -> None:
    """relocate_yourself: at the next restart, the supervisor starts Tony from this copy (its own Python)."""
    RELOCATE.parent.mkdir(parents=True, exist_ok=True)
    RELOCATE.write_text(json.dumps({"python": str(python), "root": str(root)}), encoding="utf-8")


def take_relocation() -> dict | None:
    """In the supervisor: where to start Tony from now (and forget it). None unless that copy is really there."""
    try:
        d = json.loads(RELOCATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        RELOCATE.unlink()
    except OSError:
        pass
    if not isinstance(d, dict) or not Path(str(d.get("python", ""))).is_file() \
            or not (Path(str(d.get("root", ""))) / "jarvis" / "__init__.py").is_file():
        return None
    return d


def supervise(child_args: list[str]) -> int:
    """`jarvis dashboard`: keep the real Tony running, restarting him after a self-update (or from his new folder after
    relocate_yourself)."""
    env = dict(os.environ, TONY_CHILD="1")
    root = repo_root()
    python, cwd = sys.executable, None
    while True:
        child = subprocess.Popen([python, "-m", "jarvis", *child_args], env=env, cwd=cwd)
        while True:
            try:
                code = child.wait()
                break
            except KeyboardInterrupt:   # Ctrl-C reaches Tony too: let him save and close properly
                continue
        if code != RESTART:
            return code
        moved = take_relocation()
        if moved:
            python, cwd, root = moved["python"], moved["root"], Path(moved["root"])
            print(f"Tony now runs from {cwd}. Starting him from there...")
        try:
            pending = json.loads(MARKER.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pending = {}
        if pending.get("install") and root:
            print("Installing Tony's updated dependencies...")
            subprocess.run([python, "-m", "pip", "install", "--quiet", "-e", str(root)])
        if pending:
            print(f"Tony updated himself ({pending.get('subject') or 'latest version'}). Restarting...")
        else:
            print("Restarting Tony...")
        env["TONY_NO_BROWSER"] = "1"   # the page is already open; it refreshes itself
