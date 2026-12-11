"""'Make Tony auto start whenever I turn on the machine': a 'Tony' entry in Windows' Startup apps runs
setup.bat /autostart at sign-in (minimised, no browser tab, no questions). On by default; every start makes it match
the setting (also after Tony moves folders); a switch-off in Task Manager is respected unless the user asks again."""
import re
from pathlib import Path

import pytest
import yaml

from jarvis import autostart, selfguard
from jarvis.config import load_config
from jarvis.skills import SkillContext
from jarvis.skills.autostart_skill import TRIGGERS, StartWithWindows


@pytest.fixture
def win(tmp_path, monkeypatch):
    """A Windows-like setup: Startup folder under APPDATA, Tony installed in ~/Tony; shortcuts faked as text files."""
    root = tmp_path / "home" / "Tony"
    root.mkdir(parents=True)
    (root / "setup.bat").write_text("@echo off")
    monkeypatch.setattr(selfguard, "install_root", lambda: root)
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData" / "Roaming"))
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(tmp_path / ".jarvis" / "config.yaml"))
    monkeypatch.setattr(autostart, "supported", lambda: True)
    state = {"switched_off": False, "switched_on": 0}
    monkeypatch.setattr(autostart, "switched_off_in_windows", lambda: state["switched_off"])
    monkeypatch.setattr(autostart, "switch_on_in_windows", lambda: state.__setitem__("switched_on", state["switched_on"] + 1))

    def ps(script, env, run=None):
        lnk = Path(env["TONY_LNK"])
        if script == autostart.PS_WRITE:
            lnk.write_text(f"{env['TONY_BAT']}\n{env['TONY_ARGS']}\n{env['TONY_DIR']}")
            return 0, ""
        return (0, "\n".join(lnk.read_text().splitlines()[:2])) if lnk.exists() else (0, "")
    monkeypatch.setattr(autostart, "_ps", ps)
    return {"root": root, "state": state}


def test_on_by_default():
    assert load_config()["startup"]["with_windows"] is True


def test_first_start_creates_the_startup_entry_once(win):
    assert autostart.sync({}) == "created"
    lnk = autostart.shortcut()
    assert lnk.parent.name == "Startup" and lnk.name == "Tony.lnk"
    bat, args, folder = lnk.read_text().splitlines()
    assert bat == str(win["root"] / "setup.bat") and args == "/autostart" and folder == str(win["root"])
    assert autostart.sync({}) == ""                       # already right: nothing to do, nothing announced again


def test_it_follows_tony_when_he_moves_folders(win, tmp_path, monkeypatch):
    autostart.sync({})
    new = tmp_path / "home" / "NewTony"
    new.mkdir()
    (new / "setup.bat").write_text("@echo off")
    monkeypatch.setattr(selfguard, "install_root", lambda: new)
    assert autostart.sync({}) == "repointed"
    assert autostart.shortcut().read_text().splitlines()[0] == str(new / "setup.bat")


def test_switched_off_setting_removes_it(win):
    autostart.sync({})
    assert autostart.sync({"startup": {"with_windows": False}}) == "removed"
    assert not autostart.shortcut().exists()


def test_a_task_manager_switch_off_is_respected(win):
    autostart.sync({})
    win["state"]["switched_off"] = True
    assert autostart.sync({}) == "" and win["state"]["switched_on"] == 0


def test_nothing_happens_off_windows_or_outside_a_real_install(win, monkeypatch):
    monkeypatch.setattr(autostart, "supported", lambda: False)
    assert autostart.sync({}) == "" and not autostart.shortcut().exists()
    monkeypatch.setattr(autostart, "supported", lambda: True)
    (win["root"] / "setup.bat").unlink()                  # e.g. a developer's checkout without the launcher
    assert autostart.sync({}) == "" and not autostart.shortcut().exists()


# ---- asking Tony ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said", ["Make Tony Auto start when ever I turn on the machine",
                                  "start automatically when I turn on my laptop", "don't start by yourself",
                                  "do you open when I sign in?", "stop starting with Windows", "autostart off"])
def test_the_users_words_reach_it(said):
    assert re.search(TRIGGERS, said, re.I), said


@pytest.mark.parametrize("said", ["open the start menu", "start a new blog post", "turn on the lights"])
def test_unrelated_requests_dont(said):
    assert not re.search(TRIGGERS, said, re.I), said


def mine(tmp_path):
    return yaml.safe_load((tmp_path / ".jarvis" / "config.yaml").read_text())


def test_switching_on_by_chat(win, tmp_path):
    win["state"]["switched_off"] = True                    # they'd switched it off in Task Manager, now ask again
    out = StartWithWindows(SkillContext(config={})).run(action="on")
    assert "start by myself whenever you turn on" in out and "sign in" in out
    assert autostart.shortcut().exists() and win["state"]["switched_on"] == 1
    assert mine(tmp_path)["startup"]["with_windows"] is True


def test_switching_off_by_chat_survives_restarts(win, tmp_path):
    autostart.sync({})
    cfg = {}
    out = StartWithWindows(SkillContext(config=cfg)).run(action="off")
    assert "won't start by myself" in out and not autostart.shortcut().exists()
    assert mine(tmp_path)["startup"]["with_windows"] is False
    assert autostart.sync(load_config()) == ""             # the next start doesn't put it back
    assert not autostart.shortcut().exists()


def test_status_says_what_is_really_true(win):
    ask = lambda: StartWithWindows(SkillContext(config={})).run(action="status")
    assert ask().startswith("No")
    autostart.sync({})
    assert ask().startswith("Yes")
    win["state"]["switched_off"] = True
    assert "switched off in Task Manager" in ask()


def test_says_so_off_windows(monkeypatch):
    monkeypatch.setattr(autostart, "supported", lambda: False)
    assert "only works on Windows" in StartWithWindows(SkillContext(config={})).run(action="on")


def test_the_launcher_never_waits_for_typing_when_windows_starts_it():
    bat = (Path(__file__).resolve().parent.parent / "setup.bat").read_bytes()
    assert b"\r\n" in bat                                     # batch files need CRLF
    text = bat.decode()
    assert 'if /i "%~1"=="/autostart" set "TONY_AUTOSTART=1"' in text
    assert 'if defined TONY_AUTOSTART set "TONY_NO_BROWSER=1"' in text
    assert "if errorlevel 1 if not defined TONY_AUTOSTART (" in text   # no 'paste a key' question at sign-in
