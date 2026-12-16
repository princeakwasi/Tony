"""Tony asking Claude Code in the user's terminal to fix code (jarvis/skills/claude_code.py): always asked first, one folder,
read-and-edit by default, and honest when it isn't installed or stops."""
import re
import subprocess
from pathlib import Path

import pytest

from jarvis.skills import claude_code as cc
from jarvis.skills.base import SkillContext, SkillError


def skill(config=None):
    return cc.AskClaudeCode(SkillContext(config=config or {}, memory=None, router=None))


def test_it_is_risky_so_the_user_is_asked_first():
    assert cc.AskClaudeCode.risky is True
    d = skill().describe_call({"task": "fix ads.txt", "allow_commands": True})
    assert "RUN COMMANDS" in d and "fix ads.txt" in d
    assert "read and edit files only" in skill().describe_call({"task": "x"})


def test_by_default_it_may_only_read_and_edit_files():
    cmd = cc.build_command("/bin/claude", False)
    assert cmd[:4] == ["/bin/claude", "-p", "--output-format", "text"] and cmd[-1] == "Read,Glob,Grep,Edit,Write"
    assert cc.build_command("/bin/claude", True)[-1].endswith(",Bash")


def test_the_folder_is_his_own_or_inside_the_users_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    proj = tmp_path / "blog"
    proj.mkdir()
    assert cc.pick_folder("", {}) == cc.tony_folder()
    assert cc.pick_folder(str(proj), {}) == proj.resolve()
    assert cc.pick_folder("", {"claude_code": {"folder": str(proj)}}) == proj.resolve()
    with pytest.raises(SkillError, match="home folder"):
        cc.pick_folder(str(tmp_path), {})
    with pytest.raises(SkillError, match="only let Claude Code"):
        cc.pick_folder("/etc", {})
    with pytest.raises(SkillError, match="no folder"):
        cc.pick_folder(str(tmp_path / "missing"), {})


def test_not_installed_says_how_and_that_the_login_is_theirs(monkeypatch):
    monkeypatch.setattr(cc, "find_claude", lambda: None)
    with pytest.raises(SkillError, match="npm install -g @anthropic-ai/claude-code"):
        skill().run("fix it")
    with pytest.raises(SkillError, match="what Claude Code should fix"):
        skill().run("  ")


def test_the_task_goes_in_on_stdin_and_what_it_says_comes_back(monkeypatch):
    seen = {}
    monkeypatch.setattr(cc, "find_claude", lambda: "/bin/claude")

    def fake(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return subprocess.CompletedProcess(cmd, 0, stdout="I fixed ads.txt.\n", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    out = skill().run("The ads.txt is missing the publisher id.\nFix it.", timeout=90)
    assert "I fixed ads.txt." in out
    assert seen["input"].startswith("The ads.txt") and "ads.txt" not in " ".join(seen["cmd"])   # not on the command line
    assert seen["cwd"] == str(cc.tony_folder()) and seen["timeout"] == 90


def test_a_failure_or_a_timeout_is_said_plainly(monkeypatch):
    monkeypatch.setattr(cc, "find_claude", lambda: "/bin/claude")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Please login first"))
    with pytest.raises(SkillError, match="not be logged in"):
        skill().run("x")

    def slow(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(SkillError, match="check them before running"):
        skill().run("x", timeout=120)


@pytest.mark.parametrize("said", ["ask claude to fix the adsense problem", "have Claude Code fix my ads.txt", "tell claude code to look at this"])
def test_the_ways_of_asking(said):
    assert re.search(cc.AskClaudeCode.triggers, said, re.I)
