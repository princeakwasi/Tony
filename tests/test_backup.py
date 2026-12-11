"""'Copy your memory folder to the cloud': Tony said the system doesn't allow him to copy it. His own rule said "never
move, copy or delete ~/.jarvis" (copying was never the danger) and robocopy, Windows' folder copier, was refused
outright. Now backup_memory copies it (a consistent snapshot of the live database) into a dated .zip in the cloud
folder on the computer or wherever the user says, keys left out unless asked."""
import os
import sqlite3
import zipfile
from pathlib import Path

import pytest

from jarvis import backup, selfguard
from jarvis.skills import SkillContext
from jarvis.skills.backup_skill import BackupMemory
from jarvis.skills.base import SkillError


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "home" / ".jarvis"
    (d / "skills").mkdir(parents=True)
    (d / "edge-profile" / "Default").mkdir(parents=True)
    (d / "logs").mkdir()
    db = sqlite3.connect(d / "jarvis.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE facts (text TEXT)")
    db.execute("INSERT INTO facts VALUES ('Sir lives in Ghana')")
    db.commit()
    (d / "env").write_text("GROQ_API_KEY=secret")
    (d / "google_token.json").write_text("{}")
    (d / "config.yaml").write_text("assistant: {name: Tony}")
    (d / "telegram.json").write_text('{"paired": [1]}')
    (d / "skills" / "my_skill.py").write_text("x = 1")
    (d / "edge-profile" / "Default" / "Cookies").write_text("c")
    (d / "logs" / "tony.log").write_text("log")
    yield d, db                                         # the connection stays open: Tony is running
    db.close()


def names(z):
    return set(zipfile.ZipFile(z).namelist())


def test_a_backup_holds_memory_and_settings_but_not_keys_or_browser_profiles(data, tmp_path):
    d, db = data
    db.execute("INSERT INTO facts VALUES ('written while running')")
    db.commit()
    res = backup.make(tmp_path / "OneDrive" / "Tony backups", data=d)
    got = names(res["path"])
    assert {".jarvis/jarvis.db", ".jarvis/config.yaml", ".jarvis/telegram.json", ".jarvis/skills/my_skill.py",
            "RESTORE.txt"} <= got
    assert not any(n.endswith(("/env", "google_token.json", "-wal", "-shm")) or "edge-profile" in n or "logs/" in n
                   for n in got)
    assert res["path"].name.startswith("Tony-memory-") and res["path"].suffix == ".zip"
    assert any("API keys" in x for x in res["left_out"]) and any("sign-ins" in x for x in res["left_out"])
    out = tmp_path / "restored"
    zipfile.ZipFile(res["path"]).extractall(out)
    rows = sqlite3.connect(out / ".jarvis" / "jarvis.db").execute("SELECT text FROM facts").fetchall()
    assert rows == [("Sir lives in Ghana",), ("written while running",)]       # complete, though Tony was running


def test_nothing_in_the_memory_folder_is_moved_or_changed(data, tmp_path):
    d, _ = data
    before = {p: p.stat().st_mtime_ns for p in d.rglob("*") if p.is_file()}
    backup.make(tmp_path / "bk", data=d)
    assert {p: p.stat().st_mtime_ns for p in d.rglob("*") if p.is_file()} == before


def test_keys_only_when_asked(data, tmp_path):
    d, _ = data
    got = names(backup.make(tmp_path / "bk", include_keys=True, data=d)["path"])
    assert ".jarvis/env" in got and ".jarvis/google_token.json" in got


def test_two_backups_in_the_same_minute_never_overwrite_each_other(data, tmp_path):
    d, _ = data
    a, b = backup.make(tmp_path / "bk", data=d)["path"], backup.make(tmp_path / "bk", data=d)["path"]
    assert a != b and a.exists() and b.exists() and not list((tmp_path / "bk").glob("*.part"))


def test_memory_kept_outside_the_folder_is_backed_up_too(data, tmp_path):
    d, _ = data
    other = tmp_path / "elsewhere.db"
    sqlite3.connect(other).execute("CREATE TABLE t (x)").connection.commit()
    assert ".jarvis/elsewhere.db" in names(backup.make(tmp_path / "bk", data=d, db=other)["path"])


def test_never_into_the_memory_folder_or_the_install(data, tmp_path):
    d, _ = data
    with pytest.raises(ValueError, match="isn't a backup"):
        backup.make(d / "backups", data=d)
    with pytest.raises(ValueError, match="my own install"):
        backup.make(selfguard.install_root() / "jarvis", data=d)


# ---- where 'the cloud' is ----
@pytest.fixture
def clouds(tmp_path, monkeypatch):
    found = []
    monkeypatch.setattr(backup, "cloud_folders", lambda: list(found))
    monkeypatch.setattr("jarvis.skills.blog.documents_dir", lambda: tmp_path / "Documents")
    return found


def test_the_cloud_is_the_cloud_folder_on_the_computer(clouds, tmp_path):
    clouds += [("OneDrive", tmp_path / "OneDrive"), ("Google Drive", tmp_path / "G" / "My Drive")]
    assert backup.destination("the cloud") == ("OneDrive", tmp_path / "OneDrive" / "Tony backups", True)
    assert backup.destination("") == ("OneDrive", tmp_path / "OneDrive" / "Tony backups", True)
    assert backup.destination("my Google Drive")[1] == tmp_path / "G" / "My Drive" / "Tony backups"
    with pytest.raises(ValueError, match="Dropbox isn't set up on this computer.*OneDrive"):
        backup.destination("dropbox")


def test_no_cloud_folder_is_said_plainly_never_faked(clouds, tmp_path):
    with pytest.raises(ValueError, match="no cloud-synced folder"):
        backup.destination("the cloud")
    assert backup.destination("") == ("Documents", tmp_path / "Documents" / "Tony backups", False)
    name, folder, cloud = backup.destination(str(tmp_path / "USB"))
    assert folder == tmp_path / "USB" and not cloud


def test_a_folder_inside_a_cloud_folder_counts_as_the_cloud(clouds, tmp_path):
    clouds += [("OneDrive", tmp_path / "OneDrive")]
    (tmp_path / "OneDrive" / "Backups").mkdir(parents=True)
    assert backup.destination(str(tmp_path / "OneDrive" / "Backups"))[::2] == ("OneDrive", True)


def test_cloud_folders_are_found_from_windows_settings(tmp_path, monkeypatch):
    (tmp_path / "OneDrive - Personal").mkdir()
    monkeypatch.setenv("OneDrive", str(tmp_path / "OneDrive - Personal"))
    monkeypatch.delenv("OneDriveConsumer", raising=False)
    monkeypatch.delenv("OneDriveCommercial", raising=False)
    assert ("OneDrive", tmp_path / "OneDrive - Personal") in backup.cloud_folders()


# ---- the skill ----
@pytest.fixture
def skill(data, clouds, tmp_path, monkeypatch):
    d, _ = data
    monkeypatch.setattr(backup, "data_dir", lambda: d)
    clouds += [("OneDrive", tmp_path / "OneDrive")]
    (tmp_path / "OneDrive").mkdir()
    return BackupMemory(SkillContext(config={"memory": {"db_path": str(d / "jarvis.db")}}, memory=None))


def test_backup_memory_puts_it_in_the_cloud_and_says_what_it_left_out(skill, tmp_path):
    out = skill.run(destination="the cloud")
    assert "in OneDrive, so it's going up to the cloud by itself" in out and "Nothing in my memory folder" in out
    assert "Left out: your API keys" in out and "Tell the user exactly this" in out
    assert len(list((tmp_path / "OneDrive" / "Tony backups").glob("Tony-memory-*.zip"))) == 1


def test_a_cloud_that_isnt_there_is_an_honest_error(skill):
    with pytest.raises(SkillError, match="Dropbox isn't set up"):
        skill.run(destination="dropbox")


def test_only_a_backup_with_keys_asks_first(skill):
    assert not skill.is_risky({"destination": "onedrive"})
    assert skill.is_risky({"include_keys": True})
    assert "INCLUDING your API keys" in skill.describe_call({"include_keys": True})


@pytest.mark.parametrize("said", ["copy your memory folder to the cloud", "back up your memory to OneDrive",
                                  "Can you save a backup of yourself", "upload my .jarvis folder to google drive",
                                  "put your memory on my USB stick", "copy Tony's memory to Dropbox"])
def test_the_request_reaches_the_backup_tool(said, memory, embedder):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory), embedder)
    assert "backup_memory" in [s.name for s in reg.select(said, 6)]


# ---- the rules no longer forbid copying ----
def test_the_rules_say_a_copy_is_fine():
    from jarvis.agent.prompts import topic_rules
    rules = topic_rules(["relocate_yourself", "backup_memory"])
    assert "Never move, copy or delete" not in rules and "backup_memory" in rules
    assert "never say it isn't allowed" in rules
    assert "backup_memory" in selfguard.DATA_WHY


@pytest.mark.parametrize("cmd,refused", [
    (r'robocopy "%USERPROFILE%\.jarvis" "D:\Tony backup" /E', False),     # a copy: allowed
    ("robocopy ~/.jarvis /tmp/bk /E", False),
    ("robocopy ~/.jarvis /tmp/bk /MOVE", True),                            # moves the memory away
    ("robocopy /tmp/x ~/.jarvis /MIR", True),                              # would wipe it
    ("robocopy /tmp/x ~ /MIR", True),                                      # mirroring onto home wipes .jarvis
    ("robocopy /tmp/x /tmp/y /MIR", False),
])
def test_robocopy_is_judged_by_what_it_does(cmd, refused):
    assert bool(selfguard.command_reason(cmd)) is refused
