import pytest

from jarvis.skills.base import SkillContext, SkillError
from jarvis.skills.files import ReadFile, WriteFile


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Documents").mkdir()
    (tmp_path / ".jarvis").mkdir()
    (tmp_path / ".jarvis" / "env").write_text("GROQ_API_KEY=gsk_secret")
    (tmp_path / "AppData" / "Local" / "Google" / "Chrome").mkdir(parents=True)
    (tmp_path / "AppData" / "Local" / "Google" / "Chrome" / "Login Data").write_text("passwords")
    (tmp_path / "Music").mkdir()
    (tmp_path / "Music" / "playlist.txt").write_text("Sarkodie - Adonai")
    (tmp_path / "client_secret_123.json").write_text("{}")
    (tmp_path / "project.env").write_text("x")
    (tmp_path / ".env").write_text("SECRET=1")
    return tmp_path


def _ctx():
    return SkillContext(config={"files": {"allowed_dirs": ["~/Documents", "~"]}})


def test_whole_user_folder_is_reachable(home):
    assert "Adonai" in ReadFile(_ctx()).run(path=str(home / "Music" / "playlist.txt"))
    WriteFile(_ctx()).run(path="notes.txt", content="hi")  # relative paths go to the first folder (Documents)
    assert (home / "Documents" / "notes.txt").read_text() == "hi"


@pytest.mark.parametrize("rel", [".jarvis/env", "AppData/Local/Google/Chrome/Login Data", "client_secret_123.json", ".env"])
def test_secrets_stay_off_limits(home, rel):
    with pytest.raises(SkillError, match="off-limits"):
        ReadFile(_ctx()).run(path=str(home / rel))
    with pytest.raises(SkillError, match="off-limits"):
        WriteFile(_ctx()).run(path=str(home / rel), content="x")


def test_outside_user_folder_still_refused(home, tmp_path_factory):
    other = tmp_path_factory.mktemp("elsewhere") / "x.txt"
    other.write_text("x")
    with pytest.raises(SkillError, match="outside allowed directories"):
        ReadFile(_ctx()).run(path=str(other))


def test_real_desktop_is_always_reachable(home, monkeypatch):
    desk = home / "OneDrive" / "Desktop"
    desk.mkdir(parents=True)
    (desk / "todo.txt").write_text("post blog")
    monkeypatch.setattr("jarvis.skills.blog.desktop_dir", lambda: desk)
    ctx = SkillContext(config={"files": {"allowed_dirs": ["~/Documents"]}})  # desktop not listed
    assert "post blog" in ReadFile(ctx).run(path=str(desk / "todo.txt"))
