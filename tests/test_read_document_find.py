import pytest

from jarvis.skills.base import SkillContext, SkillError
from jarvis.skills.documents import ReadDocument
from jarvis.skills.files import ListDir


@pytest.fixture
def skill(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for d in ("Desktop/YouTube", "Desktop/Blogger", "Documents", "Downloads", ".jarvis"):
        (home / d).mkdir(parents=True)
    (home / "Desktop/YouTube/Channel growth plan.txt").write_text("Post three Shorts a week.")
    (home / "Desktop/Blogger/post one.txt").write_text("first")
    (home / "Desktop/Blogger/post two.txt").write_text("second")
    (home / "Documents/Invoice March 2026.md").write_text("Total: 500 cedis")
    (home / ".jarvis/env.txt").write_text("SECRET=1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("jarvis.skills.blog.desktop_dir", lambda: home / "Desktop")
    ctx = SkillContext(config={"files": {"allowed_dirs": [str(home / "Documents"), str(home)]}})
    return ReadDocument(ctx), home


def test_finds_the_document_from_a_folder_or_a_few_words(skill):
    rd, home = skill
    assert "three Shorts" in rd.run("Desktop/YouTube")                 # a folder with one document
    assert "three Shorts" in rd.run("the YouTube folder on my desktop")   # how a person says it
    assert "three Shorts" in rd.run("youtube")
    assert "500 cedis" in rd.run("invoice march")                       # part of a file name
    assert "500 cedis" in rd.run(str(home / "Documents/Invoice March 2026.md"))


def test_several_matches_lists_them_instead_of_failing_blindly(skill):
    rd, _ = skill
    with pytest.raises(SkillError, match="post one.txt") as e:
        rd.run("Blogger")
    assert "post two.txt" in str(e.value) and "ask which one" in str(e.value)


def test_missing_name_gives_help_not_a_python_error(skill):
    rd, _ = skill
    with pytest.raises(SkillError, match="which document"):
        rd.run(None)
    with pytest.raises(SkillError, match="couldn't find"):
        rd.run("zebra accounts")
    with pytest.raises(SkillError, match="no file or folder was given"):
        ListDir(rd.ctx).resolve(None)


def test_secrets_stay_off_limits(skill):
    rd, home = skill
    with pytest.raises(SkillError):
        rd.run(str(home / ".jarvis/env.txt"))
    with pytest.raises(SkillError):
        rd.run("env")
