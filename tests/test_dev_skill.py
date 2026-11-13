import re

import pytest

from jarvis.skills.base import SkillContext, SkillError
from jarvis.skills.dev import DraftClaudeCodePrompt, WriteAppProject


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    (home / "Desktop").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("jarvis.skills.blog.desktop_dir", lambda: home / "Desktop")
    return SkillContext(config={"files": {"allowed_dirs": [str(home / "Documents"), str(home)]}}), home


def test_writes_a_whole_project_in_one_go(ctx):
    c, home = ctx
    out = WriteAppProject(c).run("Bye Bye Blur", [
        {"path": "pubspec.yaml", "content": "name: bye_bye_blur\n"},
        {"path": "lib/main.dart", "content": "void main() {}\n"},
        {"path": "README.md", "content": "# Bye Bye Blur\n"}])
    root = home / "Documents" / "Projects" / "Bye-Bye-Blur"
    assert (root / "lib" / "main.dart").read_text() == "void main() {}\n" and "Wrote 3 file(s)" in out
    assert "NOT run or tested" in out and "build_project" in out and "Claude" not in out and WriteAppProject.risky


def test_project_files_cannot_escape_the_project_or_reach_secrets(ctx):
    c, home = ctx
    for bad in ("../../.jarvis/env", "/etc/passwd/../x", "a/../../b"):
        with pytest.raises(SkillError):
            WriteAppProject(c).run("app", [{"path": bad, "content": "x"}])
    with pytest.raises(SkillError):
        WriteAppProject(c).run("!!!", [{"path": "a.txt", "content": "x"}])
    assert not (home / ".jarvis").exists()


def test_claude_code_prompt_is_saved_with_the_project(ctx, monkeypatch):
    c, home = ctx
    copied = []
    import types, sys
    monkeypatch.setitem(sys.modules, "pyperclip", types.SimpleNamespace(copy=copied.append))
    prompt = "Build the Flutter project in this folder for Android. Fix any errors and produce a release APK."
    out = DraftClaudeCodePrompt(c).run(prompt, project="Bye Bye Blur")
    assert copied == [prompt] and "Copied the Claude Code prompt" in out and "needs a Mac" in out
    assert (home / "Documents" / "Projects" / "Bye-Bye-Blur" / "CLAUDE_CODE_PROMPT.md").read_text().strip() == prompt
    with pytest.raises(SkillError, match="too short"):
        DraftClaudeCodePrompt(c).run("build it")


def test_build_requests_go_to_the_builder_and_file_writing_only_when_asked():
    from jarvis.skills.dev import BuildProject
    for q in ("make me a website for my blog", "create a game", "build a program that renames my photos"):
        assert re.search(BuildProject.triggers, q, re.I), q
        assert not re.search(WriteAppProject.triggers, q, re.I), q
        assert not re.search(DraftClaudeCodePrompt.triggers, q, re.I), q
    assert re.search(WriteAppProject.triggers, "just write the code files for it", re.I)
    assert re.search(DraftClaudeCodePrompt.triggers, "give me a prompt for Claude Code", re.I)
    assert not re.search(BuildProject.triggers, "what's the weather in Kumasi", re.I)
