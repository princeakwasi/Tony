import json
import subprocess

import pytest

from jarvis import updater


def sh(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repos(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "MARKER", tmp_path / "marker.json")
    monkeypatch.setattr(updater, "SET_ASIDE_NOTE", tmp_path / "aside.json")
    monkeypatch.setenv("HOME", str(tmp_path))                 # copies of edits go to ~/.jarvis/local-edits: not yours
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(tmp_path / ".jarvis" / "config.yaml"))
    origin, laptop, dev = tmp_path / "origin.git", tmp_path / "laptop", tmp_path / "dev"
    sh(tmp_path, "init", "--bare", "-q", "-b", "main", str(origin))
    sh(tmp_path, "clone", "-q", str(origin), str(dev))
    for d in (dev,):
        sh(d, "config", "user.email", "t@t"), sh(d, "config", "user.name", "t")
    (dev / "app.py").write_text("v1\n")
    sh(dev, "add", "."), sh(dev, "commit", "-qm", "v1"), sh(dev, "push", "-q", "origin", "HEAD:main")
    sh(tmp_path, "clone", "-q", "-b", "main", str(origin), str(laptop))

    def publish(msg, files=None):
        for name, text in (files or {"app.py": msg + "\n"}).items():
            (dev / name).write_text(text)
        sh(dev, "add", "."), sh(dev, "commit", "-qm", msg), sh(dev, "push", "-q", "origin", "HEAD:main")
    return laptop, publish


def watcher(root, idle=lambda: True, local_edits="set_aside"):
    calls = {"restart": 0, "said": []}
    w = updater.UpdateWatcher(root, "main", 1, idle, lambda: calls.__setitem__("restart", calls["restart"] + 1),
                              say=calls["said"].append, local_edits=local_edits)
    return w, calls


def test_updates_and_restarts_when_new_code_arrives(repos):
    laptop, publish = repos
    w, calls = watcher(laptop)
    assert w.poll_once() is False and calls["restart"] == 0          # nothing new
    publish("Tony as a companion", {"app.py": "v2\n", "pyproject.toml": "deps\n"})
    assert w.poll_once() is True and calls["restart"] == 1
    assert (laptop / "app.py").read_text() == "v2\n"
    m = updater.take_marker()
    assert m["subject"] == "Tony as a companion" and m["install"] is True and updater.take_marker() is None


def test_waits_for_idle(repos, monkeypatch):
    laptop, publish = repos
    state = {"n": 0}

    def idle():
        state["n"] += 1
        return state["n"] > 2
    monkeypatch.setattr(updater.time, "sleep", lambda s: None)
    w, calls = watcher(laptop, idle)
    publish("v2")
    assert w.poll_once() is True and state["n"] == 3 and calls["restart"] == 1


def test_edits_are_kept_and_the_update_still_happens(repos, tmp_path):
    laptop, publish = repos
    (laptop / "app.py").write_text("my own change\n")
    publish("v2")
    w, calls = watcher(laptop)
    assert w.poll_once() is True and calls["restart"] == 1
    assert (laptop / "app.py").read_text() == "v2\n"
    kept = list((tmp_path / ".jarvis" / "local-edits").glob("*/app.py"))
    assert kept and kept[0].read_text() == "my own change\n"


def test_with_local_edits_stop_it_never_overwrites_your_edits(repos):
    laptop, publish = repos
    (laptop / "app.py").write_text("my own change\n")
    publish("v2")
    w, calls = watcher(laptop, local_edits="stop")
    assert w.poll_once() is False and calls["restart"] == 0
    assert (laptop / "app.py").read_text() == "my own change\n"
    assert calls["said"] and "edited" in calls["said"][0]
    w.poll_once()
    assert len(calls["said"]) == 1                                    # told once, not every 5 minutes


def test_notices_a_git_pull_you_ran_yourself(repos):
    laptop, publish = repos
    w, calls = watcher(laptop)
    publish("v2")
    sh(laptop, "pull", "-q", "origin", "main")
    assert w.poll_once() is True and calls["restart"] == 1
    assert json.loads(updater.MARKER.read_text())["install"] is False


def test_settings_defaults():
    s = updater.settings({})
    assert s["auto"] is True and s["check_minutes"] == 5 and s["branch"] == updater.DEFAULT_BRANCH
    assert updater.settings({"updates": {"auto": False}})["auto"] is False


def test_supervisor_restarts_after_update_and_installs_when_needed(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "MARKER", tmp_path / "marker.json")
    monkeypatch.setattr(updater, "SET_ASIDE_NOTE", tmp_path / "aside.json")
    monkeypatch.setenv("HOME", str(tmp_path))                 # copies of edits go to ~/.jarvis/local-edits: not yours
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(tmp_path / ".jarvis" / "config.yaml"))
    monkeypatch.setattr(updater, "repo_root", lambda: tmp_path)
    runs, codes = [], iter([updater.RESTART, 3])

    class Child:
        def __init__(self, cmd, env=None, cwd=None):
            runs.append((cmd, dict(env or {})))
            if len([r for r in runs if "jarvis" in r[0]]) == 1:
                updater.MARKER.write_text(json.dumps({"install": True, "subject": "v2"}))
            self.code, self.interrupted = next(codes), False

        def wait(self):
            if not self.interrupted:          # first wait: you pressed Ctrl-C; Tony keeps closing
                self.interrupted = True
                raise KeyboardInterrupt
            return self.code
    monkeypatch.setattr(updater.subprocess, "Popen", Child)
    monkeypatch.setattr(updater.subprocess, "run", lambda cmd, **k: runs.append((cmd, {})))
    assert updater.supervise(["dashboard"]) == 3                     # child's own exit code passes through
    tony = [r for r in runs if "jarvis" in r[0]]
    pip = [r for r in runs if "pip" in r[0]]
    assert len(tony) == 2 and len(pip) == 1
    assert tony[0][1]["TONY_CHILD"] == "1" and "TONY_NO_BROWSER" not in tony[0][1]
    assert tony[1][1]["TONY_NO_BROWSER"] == "1"                      # no second browser tab after a restart


def test_update_yourself_skill(repos, monkeypatch):
    import re
    import types

    from jarvis.skills.base import SkillContext
    from jarvis.skills.update_skill import UpdateTony
    laptop, publish = repos
    monkeypatch.setattr(updater, "repo_root", lambda: laptop)
    monkeypatch.setenv("TONY_BRANCH", "main")
    w, calls = watcher(laptop)
    timers = []
    monkeypatch.setattr("jarvis.skills.update_skill.threading.Timer",
                        lambda s, f: types.SimpleNamespace(start=lambda: timers.append(f)))
    ctx = SkillContext(config={})
    ctx.app = types.SimpleNamespace(update_watcher=w)
    assert "already on the latest version" in UpdateTony(ctx).run() and not timers
    publish("Telegram pairing fix")
    out = UpdateTony(ctx).run()
    assert "Telegram pairing fix" in out and "restarting" in out and len(timers) == 1
    timers[0]()                                     # the delayed check restarts Tony into the new code
    assert calls["restart"] == 1
    assert re.search(UpdateTony.triggers, "Tony, update yourself", re.I)
