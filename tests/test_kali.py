"""Tony's Kali platform: he knows/searches/recommends the whole catalogue, runs ONLY the safe subset (own machine,
or a target registered as yours), hands over a guided command for offensive tools, and never runs anything from a
background task, untrusted content, or while the user is away."""
import json
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis import autonomy, kali, scope
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.kali_skill import KaliCatalog, MyScope, SecurityScan


# ---- the catalogue ------------------------------------------------------------------------------------------------

def test_catalogue_covers_every_category_with_a_clear_tier():
    cats = {t["category"] for t in kali.catalog()}
    assert cats == set(kali.CATEGORIES) and len(kali.catalog()) > 80
    assert all(t["tier"] in kali.TIERS for t in kali.catalog())


def test_offensive_tools_are_guided_or_info_never_runnable():
    for name in ("sqlmap", "hydra", "metasploit", "aircrack-ng", "reaver", "bettercap", "set", "empire", "mimikatz"):
        assert kali.get(name)["tier"] in ("guided", "info")
        assert kali.runnable(name) != ""                              # Tony will not run it
    # the safe subset is runnable
    for name in ("nmap", "nikto", "whatweb", "lynis", "clamav", "exiftool", "binwalk"):
        assert kali.runnable(name) == ""


def test_search_and_recommend():
    assert any(t["name"] == "nmap" for t in kali.search("port scan network"))
    assert [t["name"] for t in kali.recommend("analyse my network")][:1] == ["nmap"]
    assert "yara" in [t["name"] for t in kali.recommend("investigate malware")]
    assert kali.recommend("bake a cake") == []


def test_installed_detection_is_live(monkeypatch):
    inst = kali.installed(which=lambda n: "/usr/bin/" + n if n in ("nmap", "nikto") else None,
                          version=lambda p: "7.94" if p == "nmap" else "")
    assert set(inst) == {"nmap", "nikto"} and inst["nmap"] == "7.94"


def test_a_discovered_unknown_package_is_information_only(monkeypatch):
    out = kali.discover_extra(run=lambda cmd: (0, "wifite kali/net\nsome-new-kali-tool kali/misc\nvim editors/text\n"))
    assert out == ["some-new-kali-tool"]                              # unknown kali pkg -> info-only; wifite catalogued, vim not kali
    assert kali.get("some-new-kali-tool") is None                    # discovery grants no integration/execution


# ---- scope: only your own targets --------------------------------------------------------------------------------

def test_scope_registers_and_matches_only_what_you_own(memory):
    assert scope.add(memory, "192.168.1.0/24") == ("network", "192.168.1.0/24")
    assert scope.add(memory, "https://Example.com/path") == ("domain", "example.com")
    assert scope.in_scope(memory, "192.168.1.50") and scope.in_scope(memory, "192.168.1.0/28")
    assert scope.in_scope(memory, "api.example.com") and scope.in_scope(memory, "https://example.com")
    assert not scope.in_scope(memory, "10.0.0.5") and not scope.in_scope(memory, "google.com")
    assert not scope.safe_target("example.com; rm -rf /") and scope.safe_target("192.168.1.1")


# ---- running: the four gates -------------------------------------------------------------------------------------

@pytest.fixture
def scan(memory):
    ctx = SkillContext(config={}, memory=memory)
    ctx.app = SimpleNamespace(cfg={})
    return SecurityScan(ctx)


def test_a_scan_tool_refuses_a_target_you_did_not_register(scan):
    out = scan.run(tool="nmap", target="8.8.8.8")
    assert "isn't registered as yours" in out and "only scan your own things" in out


def test_a_scan_runs_against_a_registered_target(scan, memory, monkeypatch):
    scope.add(memory, "192.168.1.0/24")
    monkeypatch.setattr(kali, "run_tool", lambda n, t: {"ok": True, "output": "22/tcp open ssh", "cmd": f"nmap {t}"})
    out = scan.run(tool="nmap", target="192.168.1.10")
    assert "22/tcp open ssh" in out and "Ran: nmap 192.168.1.10" in out


def test_a_local_tool_needs_no_target(scan, monkeypatch):
    monkeypatch.setattr(kali, "run_tool", lambda n, t: {"ok": True, "output": "Hardening index: 68", "cmd": "lynis audit system"})
    assert "Hardening index: 68" in scan.run(tool="lynis")


def test_an_offensive_tool_is_never_run_only_guided(scan, memory):
    scope.add(memory, "mine.com")
    out = scan.run(tool="sqlmap", target="https://mine.com/p?id=1")
    assert "I don't run sqlmap myself" in out and "sqlmap -u" in out and "Ran:" not in out


def test_a_scan_is_refused_from_a_background_task(scan, monkeypatch):
    from jarvis import jobs
    tok = jobs.CURRENT.set(jobs.Job(1, "x", "x"))
    try:
        assert "background task" in (scan.precheck({"tool": "nmap", "target": "192.168.1.1"}) or "")
    finally:
        jobs.CURRENT.reset(tok)


def test_security_tools_never_run_unattended():
    assert "run_security_tool" in autonomy.NEVER and "install_security_tool" in autonomy.NEVER
    ok, _ = autonomy.may_proceed(autonomy.settings({}), "run_security_tool", "run nmap against my network", {})
    assert ok is False


def test_the_scan_tool_is_always_risky(scan):
    assert scan.risky is True


# ---- the skills surface the right things -------------------------------------------------------------------------

def test_my_targets_skill(memory):
    sk = MyScope(SkillContext(config={}, memory=memory))
    assert "Registered your network" in sk.run(action="add", target="192.168.0.0/24")
    assert "192.168.0.0/24" in sk.run()
    assert "Removed" in sk.run(action="remove", target="192.168.0.0/24")


def test_catalog_skill_lists_recommends_and_describes(memory, monkeypatch):
    monkeypatch.setattr(kali, "installed", lambda *a, **k: {"nmap": "7.94"})
    sk = KaliCatalog(SkillContext(config={}, memory=memory))
    assert "categories" in sk.run(action="list")
    assert "nmap" in sk.run(action="recommend", query="scan my network")
    assert "I won't run" in sk.run(action="describe", query="sqlmap") or "give you the command" in sk.run(action="describe", query="sqlmap")
    assert "nmap" in sk.run(action="installed")


def test_tool_selection_reaches_the_skills(memory, embedder):
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory), embedder)
    want = {"what kali tools do i have": "kali_tools", "which tool can scan my network": "kali_tools",
            "scan my network 192.168.1.0/24 with nmap": "run_security_tool", "my domain is example.com": "my_targets"}
    for q, tool in want.items():
        assert tool in [s.name for s in reg.select(q, 6)], (q, tool)
