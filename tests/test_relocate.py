"""'Move all your skills and important files to the Tony folder': Tony builds a complete working copy there (git clone
pointed at GitHub, its own fresh .venv), points the Desktop icon at it and switches over; ~/.jarvis never moves. He
used to improvise a script for this and fail on a folder he made up (Tony\\skills)."""
import json
import re
import subprocess
import types

import pytest

from jarvis import selfguard, updater
from jarvis.skills import SkillContext
from jarvis.skills import relocate_skill as rel
from jarvis.skills.base import SkillError
from jarvis.skills.relocate_skill import RelocateTony


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Tony running from ~/old-tony (a git copy whose origin is GitHub); personal data in ~/.jarvis."""
    h = tmp_path / "home"
    root = h / "old-tony"
    (root / "jarvis" / "skills").mkdir(parents=True)
    (root / "jarvis" / "__init__.py").write_text("")
    (root / "setup.bat").write_text("@echo off")
    (h / ".jarvis" / "skills").mkdir(parents=True)
    (h / ".jarvis" / "skills" / "my_skill.py").write_text("x = 1")
    sh(root, "init", "-q", "-b", "mybranch")
    sh(root, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    sh(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "v1")
    sh(root, "remote", "add", "origin", "https://github.com/princeakwasi/Tony.git")
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setattr(selfguard, "install_root", lambda: root)
    monkeypatch.setattr(updater, "RELOCATE", h / ".jarvis" / "relocate.json")
    return h


def fake_runner(calls, reports_from=None):
    """Real git; venv/pip/'which copy do you load' faked (no network, no minutes-long installs)."""
    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "git":
            return subprocess.run(cmd, **kw)
        if cmd[1:3] == ["-m", "venv"]:
            py = rel.venv_python(rel.Path(cmd[3]).parent)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if "-I" in cmd:                                   # the copy's python reports which code it loads
            folder = reports_from(cmd) if reports_from else rel.Path(cmd[0]).parents[2]
            return types.SimpleNamespace(returncode=0, stdout=str(folder / "jarvis" / "__init__.py"), stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")    # pip
    return run


def skill(home, calls, app=None, reports_from=None):
    ctx = SkillContext(config={}, registry=types.SimpleNamespace(skills={f"s{i}": i for i in range(210)}))
    if app is not None:
        ctx.app = app
    s = RelocateTony(ctx)
    s.runner = staticmethod(fake_runner(calls, reports_from))
    return s


def test_the_users_own_words_reach_it():
    for said in ("Now move all the skills and important files to Tony folder", "move yourself to the Tony folder",
                 "where are your files?", "where do you keep your skills"):
        assert re.search(rel.TRIGGERS, said, re.I), said
    assert not re.search(rel.TRIGGERS, "open my downloads folder", re.I)


def test_folder_names_mean_folders_in_home(home):
    for said in ("Tony", "the Tony folder", "my Tony folder", "~/Tony", str(home / "Tony")):
        assert rel.target_folder(said) == (home / "Tony").resolve(), said


def test_where_explains_both_places_and_that_data_stays(home):
    out = skill(home, []).run(action="where")
    assert str(home / "old-tony" / "jarvis" / "skills") in out and "210" in out
    assert str(home / ".jarvis") in out and "1 skill I wrote myself" in out and "stays there on purpose" in out


def test_already_there_says_so_and_moves_nothing(home):
    calls = []
    out = skill(home, calls).run(action="move", folder=str(home / "old-tony"))
    assert "already running from" in out and not [c for c in calls if "clone" in c]
    assert not skill(home, []).is_risky({"action": "move", "folder": str(home / "old-tony")})


@pytest.mark.parametrize("folder,says", [
    ("", "which folder"),
    ("~/.jarvis", "personal data folder"),
    ("~/.jarvis/stuff", "personal data folder"),
    ("~/old-tony/jarvis/new", "inside your current install"),
    ("~", "holds your current install"),
])
def test_refuses_folders_that_would_break_him(home, folder, says):
    assert says in skill(home, []).precheck({"action": "move", "folder": folder})


def test_refuses_a_folder_with_other_peoples_things(home):
    (home / "Tony").mkdir()
    (home / "Tony" / "homework.docx").write_text("x")
    assert "already has other things" in skill(home, []).precheck({"action": "move", "folder": "Tony"})


def test_moves_himself_into_a_new_tony_folder_and_switches_over(home, monkeypatch):
    timers, restarted = [], []
    monkeypatch.setattr(rel.threading, "Timer", lambda s, f: types.SimpleNamespace(start=lambda: timers.append(f)))
    calls = []
    s = skill(home, calls, app=types.SimpleNamespace(restart=lambda: restarted.append(1)))
    assert s.is_risky({"action": "move", "folder": "Tony"})        # asks first
    assert s.precheck({"action": "move", "folder": "Tony"}) is None
    out = s.run(action="move", folder="Tony")
    t = home / "Tony"
    assert (t / "jarvis" / "__init__.py").is_file() and sh(t, "rev-parse", "--abbrev-ref", "HEAD") == "mybranch"
    assert sh(t, "remote", "get-url", "origin") == "https://github.com/princeakwasi/Tony.git"   # updates from GitHub
    assert (t / ".venv" / ".tony_ready").is_file()
    assert any(c[1:3] == ["-m", "venv"] for c in calls) and any("pip" in c and "-e" in c for c in calls)
    assert json.loads(updater.RELOCATE.read_text())["root"] == str(t)   # the supervisor starts the new copy
    assert len(timers) == 1 and "switching over now" in out
    assert str(home / ".jarvis") in out and "nothing is lost" in out
    assert (home / ".jarvis" / "skills" / "my_skill.py").is_file()    # personal data untouched
    assert (home / "old-tony" / "setup.bat").is_file()                # the old copy is left as it was


def test_without_the_supervisor_it_says_how_to_switch(home):
    out = skill(home, []).run(action="move", folder="Tony")
    assert "close me and start me from" in out or "double-click the Tony icon" in out


def test_reuses_a_copy_already_there_and_rebuilds_a_copied_venv(home):
    """His failed move had left a full ~/Tony copy behind, with a .venv copied from the old place."""
    root, t = home / "old-tony", home / "Tony"
    subprocess.run(["git", "clone", "-q", "--branch", "mybranch", str(root), str(t)], check=True, capture_output=True)
    (root / "new.txt").write_text("v2")
    sh(root, "add", "-A")
    sh(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "v2")
    old_py = rel.venv_python(t)
    old_py.parent.mkdir(parents=True)
    old_py.write_text("")                                         # copied: still loads the OLD copy's code
    calls = []
    reports = lambda cmd: root if rel.Path(cmd[0]) == old_py and not any(c[1:3] == ["-m", "venv"] for c in calls) else t
    out = skill(home, calls, reports_from=reports).run(action="move", folder="Tony")
    assert sh(t, "rev-parse", "HEAD") == sh(root, "rev-parse", "HEAD")      # brought up to this version
    assert any(c[1:3] == ["-m", "venv"] for c in calls)                   # the copied .venv was rebuilt
    assert "Done" in out


def test_leaves_alone_a_copy_with_hand_edits(home):
    root, t = home / "old-tony", home / "Tony"
    subprocess.run(["git", "clone", "-q", "--branch", "mybranch", str(root), str(t)], check=True, capture_output=True)
    (t / "setup.bat").write_text("edited by hand")
    with pytest.raises(SkillError, match="edited by hand"):
        skill(home, []).run(action="move", folder="Tony")
    assert (t / "setup.bat").read_text() == "edited by hand"


def test_supervisor_starts_the_relocated_copy(home, tmp_path, monkeypatch):
    t = home / "Tony"
    (t / "jarvis").mkdir(parents=True)
    (t / "jarvis" / "__init__.py").write_text("")
    py = rel.venv_python(t)
    py.parent.mkdir(parents=True)
    py.write_text("")
    monkeypatch.setattr(updater, "MARKER", tmp_path / "marker.json")
    monkeypatch.setattr(updater, "repo_root", lambda: home / "old-tony")
    runs, codes = [], iter([updater.RESTART, 3])

    class Child:
        def __init__(self, cmd, env=None, cwd=None):
            runs.append((cmd, cwd))
            if len(runs) == 1:
                updater.request_relocation(py, t)
            self.code = next(codes)

        def wait(self):
            return self.code
    monkeypatch.setattr(updater.subprocess, "Popen", Child)
    assert updater.supervise(["dashboard"]) == 3
    assert runs[1] == ([str(py), "-m", "jarvis", "dashboard"], str(t))
    assert not updater.RELOCATE.exists()


def test_a_bogus_relocation_request_is_ignored(home):
    updater.request_relocation(home / "nowhere" / "python", home / "nowhere")
    assert updater.take_relocation() is None
