"""'I couldn't update myself: you've edited Tony's files' — settings typed into config.yaml (as the README used to
say) no longer block updates: they move to ~/.jarvis/config.yaml, every edit is kept, and the update goes ahead."""
import json
import subprocess

import pytest
import yaml

from jarvis import updater

ID = ["-c", "user.name=T", "-c", "user.email=t@t"]
CONFIG_V1 = "blog:\n  blogger_blog_id: \"\"\n  drafts_per_day: 1\nemail:\n  address: \"\"\n"
CONFIG_V2 = CONFIG_V1 + "updates:\n  auto: true\n"


def run(cwd, *args):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    gcfg = tmp_path / "gitconfig"
    gcfg.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gcfg))         # no git identity, like a fresh Windows install
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(home / ".jarvis" / "config.yaml"))
    monkeypatch.setattr(updater, "SET_ASIDE_NOTE", home / ".jarvis" / "update_set_aside.json")
    origin, work, laptop = tmp_path / "origin.git", tmp_path / "work", tmp_path / "laptop"
    run(tmp_path, "init", "--bare", "-b", "main", str(origin))
    run(tmp_path, "init", "-b", "main", str(work))
    (work / "config.yaml").write_text(CONFIG_V1)
    (work / "tool.py").write_text("print('v1')\n")
    run(work, "add", ".")
    run(work, *ID, "commit", "-m", "v1")
    run(work, "remote", "add", "origin", str(origin))
    run(work, "push", "origin", "main")
    run(tmp_path, "clone", str(origin), str(laptop))
    # a new version on GitHub
    (work / "config.yaml").write_text(CONFIG_V2)
    (work / "tool.py").write_text("print('v2')\n")
    run(work, "add", ".")
    run(work, *ID, "commit", "-m", "v2: new feature")
    run(work, "push", "origin", "main")
    return laptop, home


def mine(home):
    p = home / ".jarvis" / "config.yaml"
    return yaml.safe_load(p.read_text()) if p.is_file() else {}


def test_settings_typed_into_config_yaml_move_and_the_update_goes_ahead(repos):
    laptop, home = repos
    (laptop / "config.yaml").write_text(CONFIG_V1.replace('blogger_blog_id: ""', 'blogger_blog_id: "12345"')
                                        .replace('address: ""', 'address: "me@gmail.com"'))
    res = updater.check_and_apply(laptop, "main")
    assert res["updated"], res
    assert "updates:" in (laptop / "config.yaml").read_text()              # Tony's new version is in place
    assert mine(home) == {"blog": {"blogger_blog_id": "12345"}, "email": {"address": "me@gmail.com"}}
    assert sorted(res["set_aside"]["settings"]) == ["blog.blogger_blog_id", "email.address"]
    assert "12345" in run(laptop, "stash", "show", "-p")                     # also kept in a git stash
    copies = res["set_aside"]["copies"]
    assert "12345" in open(f"{copies}/config.yaml").read()
    from jarvis.config import load_config  # and Tony actually uses them on top of the new config
    cfg = load_config()
    assert cfg is not None


def test_edited_code_is_copied_and_replaced_by_the_new_version(repos):
    laptop, home = repos
    (laptop / "tool.py").write_text("print('my hotfix')\n")
    res = updater.check_and_apply(laptop, "main")
    assert res["updated"] and (laptop / "tool.py").read_text() == "print('v2')\n"
    assert "my hotfix" in open(f"{res['set_aside']['copies']}/tool.py").read()
    words = updater.set_aside_words(updater.take_set_aside_note())
    assert "tool.py" in words and "local-edits" in words


def test_your_own_personal_settings_always_win(repos):
    laptop, home = repos
    (home / ".jarvis").mkdir(parents=True, exist_ok=True)
    (home / ".jarvis" / "config.yaml").write_text("blog:\n  blogger_blog_id: '999'\n")
    (laptop / "config.yaml").write_text(CONFIG_V1.replace('blogger_blog_id: ""', 'blogger_blog_id: "12345"'))
    res = updater.check_and_apply(laptop, "main")
    assert res["updated"] and mine(home)["blog"]["blogger_blog_id"] == "999"


def test_stop_keeps_the_old_behaviour_and_names_the_files(repos):
    laptop, _ = repos
    (laptop / "tool.py").write_text("x\n")
    res = updater.check_and_apply(laptop, "main", local_edits="stop")
    assert not res["updated"] and "tool.py" in res["reason"]


def test_a_clean_copy_updates_as_before(repos):
    laptop, _ = repos
    res = updater.check_and_apply(laptop, "main")
    assert res["updated"] and not res["set_aside"]


def test_the_one_time_manual_stash_still_keeps_the_settings(repos):
    """The old updater on the laptop needs one manual stash + pull; the new Tony then moves the settings."""
    laptop, home = repos
    (laptop / "config.yaml").write_text(CONFIG_V1.replace("drafts_per_day: 1", "drafts_per_day: 3"))
    run(laptop, *ID, "stash", "push", "-m", "Tony update: my edits")
    run(laptop, "pull", "--ff-only", "origin", "main")
    assert updater.migrate_stashed_configs(laptop) == ["blog.drafts_per_day"]
    assert mine(home)["blog"]["drafts_per_day"] == 3
    assert updater.migrate_stashed_configs(laptop) == []                      # only once
    assert "drafts_per_day" in updater.set_aside_words(updater.take_set_aside_note())


def test_watcher_says_the_real_reason(repos):
    laptop, _ = repos
    (laptop / "tool.py").write_text("x\n")
    said = []
    w = updater.UpdateWatcher(laptop, "main", 5, lambda: True, lambda: None, say=said.append, local_edits="stop")
    w.poll_once()
    assert said and "tool.py" in said[0] and "git status" not in said[0]
