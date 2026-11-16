"""Tony checks his OWN safety and the laptop's basics: finds a key file git could upload, approvals turned off,
unattended actions, the firewall off; fixes the few safe ones (with approval) and verifies; reports the rest; and
never leaks a real key in the report."""
import json
import os
import stat
import subprocess
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis import channels, repair, safety_audit
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.safety_skill import SecurityCheck


def app(cfg=None, memory=None):
    return SimpleNamespace(cfg=cfg or {}, memory=memory)


# ---- approvals / autonomy / updates (the user's own settings: reported, never changed) ----------------------------

def test_approvals_off_and_unattended_are_flagged_but_not_fixable():
    ps = safety_audit._access_posture(app({"approval": {"mode": "none"}, "autonomy": {"when_no_answer": "proceed"}}))
    ids = {p.id for p in ps}
    assert "sec.approve_none" in ids and "sec.unattended" in ids
    assert all(not p.fixable and p.you for p in ps)                  # the user decides; Tony won't change it


def test_a_floor_tool_on_the_never_prompt_list_is_flagged():
    [p] = [p for p in safety_audit._access_posture(app({"approval": {"mode": "actions", "allow": ["run_shell"]}}))
           if p.id == "sec.floor_allowed"]
    assert "run_shell" in p.what and not p.fixable


def test_good_settings_raise_nothing():
    assert safety_audit._access_posture(app({"approval": {"mode": "actions"}})) == []
    assert safety_audit._update_posture(app({"updates": {"auto": True, "require_tests": True}})) == []


def test_auto_update_without_the_test_gate_is_flagged():
    [p] = safety_audit._update_posture(app({"updates": {"auto": True, "require_tests": False}}))
    assert p.id == "sec.updates_untested" and "require_tests" in p.you


# ---- secrets (fixable, and only Tony's own files) -----------------------------------------------------------------

def test_a_key_file_git_could_upload_is_found_and_fixed(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    env = repo / ".env"
    env.write_text("GROQ_API_KEY=gsk_realkeyvalue123456\n")
    monkeypatch.chdir(repo)
    from jarvis import updater
    monkeypatch.setattr(updater, "repo_root", lambda: repo)
    [p] = [x for x in safety_audit._secrets_exposure(app()) if x.id == "sec.env_in_git"]
    assert p.fixable and p.safe
    assert repair.fix([p])[0]["ok"]                                  # verified: now ignored
    assert ".env" in (repo / ".gitignore").read_text()
    assert subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", ".env"]).returncode == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_world_readable_key_file_is_tightened(tmp_path, monkeypatch):
    base = tmp_path / ".jarvis"
    base.mkdir()
    env = base / "env"
    env.write_text("GEMINI_API_KEY=AIzaSyRealKeyValue1234567\n")
    env.chmod(0o644)
    monkeypatch.setattr(safety_audit, "_env_files", lambda: [env])
    [p] = [x for x in safety_audit._secrets_exposure(app()) if x.id == "sec.env_perms"]
    assert repair.fix([p])[0]["ok"] and stat.S_IMODE(env.stat().st_mode) == 0o600


def test_a_key_sitting_in_the_log_is_blanked(tmp_path, monkeypatch):
    log = tmp_path / "tony.log"
    monkeypatch.setenv("JARVIS_LOG_FILE", str(log))
    monkeypatch.setenv("GROQ_API_KEY", "gsk_averyrealsecretkey000")
    monkeypatch.setattr(safety_audit, "_env_files", lambda: [])
    log.write_text("starting up with GROQ_API_KEY=gsk_averyrealsecretkey000 loaded\n")
    [p] = [x for x in safety_audit._secrets_exposure(app()) if x.id == "sec.key_in_log"]
    assert repair.fix([p])[0]["ok"] and "gsk_averyrealsecretkey000" not in log.read_text()


# ---- the laptop (injected command runner, so it runs anywhere) ----------------------------------------------------

def test_laptop_basics_are_flagged_from_the_real_answers():
    def run(script):
        if "FirewallProfile" in script:
            return "Public"
        if "BitLocker" in script:
            return "0"
        if "Update.Session" in script:
            return "4"
        if "ScreenSaveActive" in script:
            return "0"
        return ""
    ids = {p.id for p in safety_audit._laptop(app(), run=run)}
    assert ids == {"sec.firewall_off", "sec.disk_unencrypted", "sec.updates_pending", "sec.no_autolock"}
    # a healthy laptop: no disabled firewall profiles, BitLocker on, no pending updates, screensaver lock on
    healthy = lambda s: "" if "Firewall" in s else ("1" if "BitLocker" in s else "0" if "Update.Session" in s else "1")
    assert safety_audit._laptop(app(), run=healthy) == []


# ---- the report, and the skill ------------------------------------------------------------------------------------

def test_the_report_never_shows_a_real_key(monkeypatch):
    tok = "123456789:ABCDEFroughly35charslongtelegramtoken00"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", tok)
    p = repair.Problem("x", "Secrets", f"a key {tok} is in the log", you="remove it")
    assert tok not in safety_audit.describe([p])


def test_nothing_wrong_says_so():
    assert "nothing that needs attention" in safety_audit.describe([])


def test_the_skill_checks_then_fixes_only_with_approval(memory, embedder, monkeypatch):
    fixed = {"done": False}
    p = repair.Problem("sec.env_in_git", "Secrets", "keys file could be uploaded", fix="add it to .gitignore",
                       apply=lambda: fixed.update(done=True) or "added it", still=lambda: not fixed["done"], safe=True)
    note = repair.Problem("sec.approve_none", "Approvals", "approval is off", you="set mode to actions")
    monkeypatch.setattr(safety_audit, "find", lambda a, run=None: [p, note])
    ctx = SkillContext(config={}, memory=memory)
    ctx.app = app()
    sk = SecurityCheck(ctx)
    out = sk.run(action="check")
    assert "I can fix this" in out and "approval is off" in out and not fixed["done"]
    answers = iter([True])
    channels.use(SimpleNamespace(confirm=lambda d: next(answers, False)))
    try:
        rep = sk.run(action="fix")
    finally:
        channels.use(None)
    assert fixed["done"] and "added it" in rep


def test_find_survives_a_broken_check(monkeypatch):
    monkeypatch.setattr(safety_audit, "_access_posture", lambda a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert isinstance(safety_audit.find(app({"updates": {"auto": True, "require_tests": False}})), list)
