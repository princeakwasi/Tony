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


# ---- expansion: live discovery, registry, and new curated tools ---------------------------------------------------

def _apt(depends: dict, shows: dict | None = None):
    """Fake apt-cache: depends -> {metapkg: [pkgs]}, show -> {pkg: description}."""
    def run(cmd):
        if cmd[:2] == ["apt-cache", "depends"]:
            meta = cmd[-1]
            return (0, "\n".join(f"  Depends: {p}" for p in depends.get(meta, [])))
        if cmd[:2] == ["apt-cache", "show"]:
            return (0, f"Package: {cmd[-1]}\nVersion: 1.0\nDescription: {(shows or {}).get(cmd[-1], 'a tool')}\n")
        return (1, "")
    return run


def test_discovery_reads_the_metapackages_and_adds_info_only(memory):
    run = _apt({"kali-tools-web": ["nikto", "zzuf-new-tool", "kali-tools-web"],
                "kali-tools-exploitation": ["metasploit-framework", "brand-new-exploit"]},
               {"zzuf-new-tool": "a new web helper", "brand-new-exploit": "a new exploit"})
    rows = kali.discover_catalog(run=run, with_desc=True)
    names = {r["name"] for r in rows}
    assert "zzuf-new-tool" in names and "brand-new-exploit" in names and "kali-tools-web" not in names
    assert all(r["tier"] == "info" for r in rows)                    # discovery grants no execution
    kali.save_discovered(memory, rows)
    pool = kali.merged(memory)
    assert kali.get("brand-new-exploit", pool) is not None and kali.get("brand-new-exploit") is None   # not curated
    assert any("new web helper" in (r.get("what") or "") for r in rows)


def test_a_discovered_tool_is_installable_but_never_run(memory, monkeypatch):
    kali.save_discovered(memory, [{"name": "brand-new-exploit", "package": "brand-new-exploit",
                                   "category": "Exploitation Frameworks", "tier": "info", "what": "x", "source": "kali-repo"}])
    ctx = SkillContext(config={}, memory=memory)
    ctx.app = SimpleNamespace(cfg={})
    out = SecurityScan(ctx).run(tool="brand-new-exploit", target="")
    assert "information-only" in out and "won't run it" in out


def test_the_integration_registry_counts_are_honest(memory):
    c = kali.registry(memory)["counts"]
    assert c["catalogued"] == len(kali.catalog()) and c["categories"] == 25
    assert c["executable"] == c["fully_integrated"] + c["supervised"]
    # every tool the registry calls executable really has a runner
    for r in kali.registry(memory)["rows"]:
        if r["executable"]:
            assert kali.has_runner(r["name"]), r["name"]
        if r["tier"] in ("guided", "info"):
            assert not r["executable"]                               # offensive/manual never executable


def test_famous_offensive_tools_present_and_guided():
    for n in ("impacket", "netexec", "responder", "nuclei"):
        assert kali.get(n) and kali.get(n)["tier"] in ("guided", "info") and kali.runnable(n) != ""


def test_new_scan_tools_have_runners_and_are_owned_target_gated(memory, monkeypatch):
    scope.add(memory, "mine.com")
    ctx = SkillContext(config={}, memory=memory); ctx.app = SimpleNamespace(cfg={})
    monkeypatch.setattr(kali, "run_tool", lambda n, t: {"ok": True, "output": "TLS 1.2 ok", "cmd": f"sslscan {t}"})
    assert "TLS 1.2 ok" in SecurityScan(ctx).run(tool="sslscan", target="mine.com")
    assert "isn't registered as yours" in SecurityScan(ctx).run(tool="sslscan", target="someone-else.com")


# ---- next stage: health, history, recommend ranking, adapters, auto-sync -------------------------------------------

def test_health_check_finds_missing_binaries_and_missing_wordlists():
    # nmap/lynis installed, gobuster installed but no wordlist, nikto not installed
    which = lambda n: "/usr/bin/" + n if n in ("nmap", "lynis", "gobuster", "exiftool") else None
    h = kali.health(which=which, exists=lambda p: False)       # no wordlist, no exploitdb
    assert "nmap" in h["ok"] and "exiftool" in h["ok"]
    assert any(b["tool"] == "gobuster" and "wordlist" in b["why"] for b in h["broken"])
    assert "nikto" in h["not_installed"]
    # with the wordlist present, gobuster is healthy
    h2 = kali.health(which=which, exists=lambda p: True)
    assert "gobuster" in h2["ok"]
    assert "working" in kali.health_report(which=which, exists=lambda p: True)


def test_never_called_executable_unless_it_actually_works():
    which = lambda n: "/usr/bin/nmap" if n == "nmap" else None
    assert kali.verified_executable(which=which, exists=lambda p: True) == {"nmap"}   # only the one that works


def test_searchsploit_is_a_real_safe_offline_adapter(memory, monkeypatch):
    assert kali.runnable("searchsploit") == "" and kali.get("searchsploit")["tier"] == "local"
    got = {}
    def fake_run(argv, runner=None, timeout=20):
        got["argv"] = argv
        return (0, "Apache 2.4 exploit")
    monkeypatch.setattr(kali, "_run", fake_run)
    res = kali.run_tool("searchsploit", "apache 2.4; rm -rf /", which=lambda n: "/usr/bin/searchsploit")
    assert got["argv"][:2] == ["searchsploit", "--colour"] and ";" not in " ".join(got["argv"][2:])  # metachars stripped
    assert res["ok"]


def test_execution_history_is_logged_and_shown(memory, monkeypatch):
    scope.add(memory, "mine.com")
    ctx = SkillContext(config={}, memory=memory); ctx.app = SimpleNamespace(cfg={})
    monkeypatch.setattr(kali, "run_tool", lambda n, t: {"ok": True, "output": "ok", "cmd": f"nikto -h {t}"})
    SecurityScan(ctx).run(tool="nikto", target="mine.com")
    assert "nikto" in kali.history_text(memory) and "mine.com" in kali.history_text(memory)


def test_recommendation_engine_covers_many_goals_and_prefers_ready(memory):
    for goal, tool in [("check ssl certificate", "sslscan"), ("scan a file for a virus", "clamav"),
                       ("read photo metadata", "exiftool"), ("find directories on my web server", "gobuster"),
                       ("enumerate smb shares", "enum4linux"), ("inspect firmware", "binwalk")]:
        assert tool in [t["name"] for t in kali.recommend(goal)], goal


def test_auto_sync_adds_new_tools_as_information_only(memory):
    import jarvis.kali as K
    app = SimpleNamespace(cfg={"kali": {"enabled": True, "auto_sync": True}}, memory=memory)
    said = []
    # first sync: establishes the baseline, no "new" announcement
    K.save_discovered(memory, [])
    import time as _t
    memory.kv_set(K.DISCO_KEY, '{"at": 0, "rows": []}')         # stale
    orig = K.discover_catalog
    K.discover_catalog = lambda **k: [{"name": "newtool", "package": "newtool", "category": "OSINT",
                                       "tier": "info", "what": "", "source": "kali-repo"}]
    try:
        assert K.sync(app, said.append) is True
        assert K.get("newtool") is None and K.get("newtool", K.merged(memory)) is not None   # info-only, not curated
    finally:
        K.discover_catalog = orig


def test_verify_report_combines_registry_and_health(memory):
    rep = kali.verify_report(memory, which=lambda n: "/usr/bin/" + n if n in ("nmap", "lynis") else None,
                             exists=lambda p: True)
    assert "integration registry" in rep.lower() and "Integration health" in rep and "Categories: 25" in rep
