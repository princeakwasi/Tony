"""'Open WhatsApp', 'close Spotify', 'force close Chrome': apps found by the name people use, closed politely first,
and Tony never stops himself, his Edge window or Windows' own programs."""
import json
from types import SimpleNamespace

import pytest

from jarvis.integrations import apps, screen_windows as sw
from jarvis.skills import SkillContext
from jarvis.skills.system import OpenApp
from jarvis.skills.windows import CloseApp

START = [{"Name": "WhatsApp", "AppID": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},
         {"Name": "Spotify", "AppID": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"},
         {"Name": "Word", "AppID": "Microsoft.Office.WINWORD.EXE.15"},
         {"Name": "WordPad", "AppID": "Microsoft.Windows.WordPad"},
         {"Name": "Microsoft Teams", "AppID": "MSTeams_8wekyb3d8bbwe!MSTeams"}]


def test_best_match():
    names = [a["Name"] for a in START]
    assert apps.best_match("word", names) == "Word"                    # not WordPad
    assert apps.best_match("whatsapp", names) == "WhatsApp"
    assert apps.best_match("the spotify app", names) == "Spotify"
    assert apps.best_match("teams", names) == "Microsoft Teams"
    assert apps.best_match("whatsap", names) == "WhatsApp"               # a typo still finds it
    assert apps.best_match("photoshop", names) is None


@pytest.fixture
def windows_pc(monkeypatch):
    opened = []
    monkeypatch.setattr(apps.platform, "system", lambda: "Windows")
    monkeypatch.setattr(apps, "_START", {"at": 0.0, "apps": []})
    monkeypatch.setattr(apps.os, "startfile", lambda t: (_ for _ in ()).throw(OSError("not found")), raising=False)

    def runner(cmd, **kw):
        return SimpleNamespace(stdout=json.dumps(START), returncode=0)
    return opened, runner


def test_store_apps_open_through_the_start_menu(windows_pc):
    opened, runner = windows_pc
    found = apps.open_app("WhatsApp", runner=runner, popen=lambda c, **k: opened.append(c))
    assert found == "WhatsApp" and opened == [["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"]]


def test_everyday_names_use_the_program_directly(windows_pc, monkeypatch):
    started = []
    monkeypatch.setattr(apps.os, "startfile", started.append, raising=False)
    assert apps.open_app("calculator", runner=windows_pc[1]) == "calculator" and started == ["calc"]


def test_unknown_app_says_so_with_the_closest(windows_pc):
    _, runner = windows_pc
    with pytest.raises(apps.AppError, match="no app called 'Spotfy Premium'"):
        apps.open_app("Spotfy Premium", runner=runner, popen=lambda c, **k: None)


def test_odd_input_is_refused():
    with pytest.raises(apps.AppError):
        apps.open_app("calc & del C:\\*", runner=None)


# ---- closing ---------------------------------------------------------------------------------------------------------

class Proc:
    def __init__(self, pid, name, cmd="", alive_after_close=False):
        self.info = {"pid": pid, "name": name}
        self.pid, self._cmd, self.alive, self.sticky = pid, cmd, True, alive_after_close
        self.terminated = False

    def cmdline(self):
        return self._cmd.split()

    def is_running(self):
        return self.alive

    def terminate(self):
        self.terminated, self.alive = True, False

    def kill(self):
        self.alive = False


@pytest.fixture
def pc(monkeypatch):
    procs = {"wa": Proc(10, "WhatsApp.exe", alive_after_close=True), "sp": Proc(11, "Spotify.exe"),
             "edge_mine": Proc(12, "msedge.exe", "msedge --remote-debugging-port=9222"), "edge": Proc(13, "msedge.exe"),
             "tony": Proc(14, "python.exe"), "ex": Proc(15, "explorer.exe")}
    wins = [{"hwnd": 1, "title": "WhatsApp", "class": "x", "exe": "WhatsApp.exe"},
            {"hwnd": 2, "title": "Spotify Premium", "class": "x", "exe": "Spotify.exe"},
            {"hwnd": 3, "title": "Downloads", "class": "CabinetWClass", "exe": "explorer.exe"},
            {"hwnd": 4, "title": "Taskbar", "class": "Shell_TrayWnd", "exe": "explorer.exe"}]
    closed = []

    def close(w, a):
        closed.append(w["hwnd"])
        for p in procs.values():
            if p.info["name"].lower() == w["exe"].lower() and not p.sticky and p.info["name"] != "explorer.exe":
                p.alive = False
    import psutil
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: list(procs.values()))
    monkeypatch.setattr(psutil, "wait_procs", lambda ps, timeout=0: ([p for p in ps if not p.alive],
                                                                       [p for p in ps if p.alive]))
    monkeypatch.setattr(apps, "_tony_pids", lambda: {14})
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(sw, "list_windows", lambda: wins)
    monkeypatch.setattr(sw, "window_action", close)
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    monkeypatch.setattr(apps.time, "time", iter(range(0, 100000, 3)).__next__)
    return procs, closed


def test_close_an_app_by_its_windows(pc):
    procs, closed = pc
    res = apps.close_app("spotify")
    assert closed == [2] and res["windows"] == 1 and not res["still_running"] and not procs["sp"].terminated


def test_a_tray_app_is_reported_then_stopped_only_with_force(pc):
    procs, closed = pc
    res = apps.close_app("whatsapp")
    assert res["still_running"] == ["WhatsApp.exe"] and not procs["wa"].terminated
    res = apps.close_app("whatsapp", force=True)
    assert procs["wa"].terminated and res["stopped"] == 1


def test_never_tonys_edge_tony_or_windows_explorer(pc):
    procs, closed = pc
    apps.close_app("edge", force=True)
    assert procs["edge"].terminated and not procs["edge_mine"].terminated
    apps.close_app("python", force=True)
    assert not procs["tony"].terminated
    res = apps.close_app("file explorer", force=True)
    assert closed[-1] == 3 and 4 not in closed and not procs["ex"].terminated      # folders close, the taskbar stays


def test_close_tool_words(pc):
    tool = CloseApp(SkillContext(config={}))
    assert tool.risky and "force-stop" in tool.describe_call({"app": "WhatsApp", "force": True})
    out = tool.run(app="WhatsApp")
    assert "still running in the background" in out and "force close WhatsApp" in out
    assert tool.run(app="Zoom") == "Zoom isn't open."


def test_open_tool(monkeypatch):
    monkeypatch.setattr(apps, "open_app", lambda a: "WhatsApp")
    assert OpenApp(SkillContext(config={})).run(app="whatsapp") == "Opened WhatsApp."


@pytest.mark.parametrize("q,tool", [("open whatsapp", "open_app"), ("launch spotify", "open_app"),
                                    ("close whatsapp", "close_app"), ("quit spotify completely", "close_app"),
                                    ("force close chrome", "close_app")])
def test_requests_reach_the_tools(memory, embedder, q, tool):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    assert tool in [s.name for s in reg.select(q, 6)]
