"""Opening an app checks it really came up and offers to install a missing one; and the computer skills work on a Mac:
apps (open / quit / install with Homebrew), commands (zsh, administrator via the Mac's password box), memory backups
to iCloud and the Mac's cloud folders, and starting at login (a LaunchAgent)."""
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis import autostart, backup
from jarvis.integrations import apps, brew, control, screen_windows as sw
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills.system import OpenApp
from jarvis.skills.windows import CloseApp


def ok(stdout="", code=0, stderr=""):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)


# ---- opening on a Mac -------------------------------------------------------------------------------------------

@pytest.fixture
def mac_apps_dir(tmp_path, monkeypatch):
    d = tmp_path / "Applications"
    for name in ("Microsoft Word", "Calculator", "Terminal", "System Preferences", "Spotify", "WhatsApp", "VLC"):
        (d / f"{name}.app").mkdir(parents=True)
    monkeypatch.setattr(apps, "MAC_APP_DIRS", [str(d), str(tmp_path / "nothing-here")])
    monkeypatch.setattr(apps.platform, "system", lambda: "Darwin")
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return ok(code=0 if Path(cmd[-1]).exists() else 1)        # `open -a` works for a real .app path only
    return d, calls, runner


def test_mac_everyday_names_find_the_mac_app(mac_apps_dir):
    d, calls, runner = mac_apps_dir
    assert apps.open_app("word", runner=runner) == "Microsoft Word"
    assert calls[-1] == ["open", "-a", str(d / "Microsoft Word.app")]
    assert apps.open_app("command prompt", runner=runner) == "Terminal"
    assert apps.open_app("settings", runner=runner) == "System Preferences"     # older macOS: no System Settings
    assert apps.open_app("whatsap", runner=runner) == "WhatsApp"                 # a typo still finds it
    assert apps.open_app("the spotify app", runner=runner) == "Spotify"


def test_mac_app_not_there_is_not_installed_with_the_closest(mac_apps_dir):
    _, _, runner = mac_apps_dir
    with pytest.raises(apps.NotInstalled) as e:
        apps.open_app("Spotifie Premium", runner=runner)
    assert "on this Mac" in str(e.value)
    with pytest.raises(apps.NotInstalled):
        apps.open_app("Audacity", runner=runner)


# ---- did it really start? ---------------------------------------------------------------------------------------

def test_mac_check_asks_if_it_is_running(monkeypatch):
    monkeypatch.setattr(apps.platform, "system", lambda: "Darwin")
    seen = []

    def runner(cmd, **kw):
        seen.append(cmd)
        return ok("true\n" if len(seen) >= 2 else "false\n")
    state, note = apps.started("Spotify", "spotify", None, timeout=5, runner=runner, sleep=lambda s: None)
    assert state == "running" and "Spotify" in note
    assert seen[0] == ["osascript", "-e", 'application "Spotify" is running']
    state, note = apps.started("Spotify", "spotify", None, timeout=0, runner=lambda c, **k: ok("false"),
                               sleep=lambda s: None)
    assert state == "missing" and "isn't running" in note
    assert apps.started("X", "x", None, runner=lambda c, **k: ok(code=1))[0] == "unknown"


def test_windows_check_finds_the_new_window(monkeypatch):
    monkeypatch.setattr(apps.platform, "system", lambda: "Windows")
    win = {"hwnd": 9, "title": "WhatsApp", "exe": "WhatsApp.exe", "class": "x"}
    asked = []

    def wait(query, before, timeout=12.0, lister=None, sleep=None):
        asked.append((query, before, timeout))
        return win
    monkeypatch.setattr(sw, "wait_for_window", wait)
    state, note = apps.started("WhatsApp", "whatsapp", {1, 2}, timeout=10, sleep=lambda s: None)
    assert state == "window" and "WhatsApp" in note and asked[0] == ("WhatsApp", {1, 2}, 10)


def test_windows_check_tray_app_and_nothing(monkeypatch):
    monkeypatch.setattr(apps.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sw, "wait_for_window", lambda *a, **k: None)
    monkeypatch.setattr(apps, "app_processes", lambda name, procs=None: [object()])
    state, note = apps.started("Ollama", "ollama", set(), timeout=10)
    assert state == "running" and "system tray" in note
    monkeypatch.setattr(apps, "app_processes", lambda name, procs=None: [])
    state, note = apps.started("Ollama", "ollama", set(), timeout=10)
    assert state == "missing" and "isn't running" in note
    assert apps.started("Ollama", "ollama", None)[0] == "unknown"          # windows couldn't be listed


def test_linux_cannot_check(monkeypatch):
    monkeypatch.setattr(apps.platform, "system", lambda: "Linux")
    assert apps.started("gimp", "gimp", None) == ("unknown", "")


# ---- the open_app tool ------------------------------------------------------------------------------------------

@pytest.fixture
def tool(monkeypatch):
    t = OpenApp(SkillContext(memory=None, config={}))
    monkeypatch.setattr(apps, "windows_before", lambda: {1})
    return t


def test_tool_reports_the_window(tool, monkeypatch):
    monkeypatch.setattr(apps, "open_app", lambda a: "WhatsApp")
    monkeypatch.setattr(apps, "started", lambda f, a, b, timeout=10: ("window", "Its window is on the screen: x."))
    out = tool.run("whatsapp")
    assert out.startswith("Opened WhatsApp") and "window is on the screen" in out


def test_tool_never_claims_an_app_that_did_not_start(tool, monkeypatch):
    monkeypatch.setattr(apps, "open_app", lambda a: "Zoom")
    monkeypatch.setattr(apps, "started", lambda f, a, b, timeout=10: ("missing", "I started Zoom, but nothing"))
    with pytest.raises(SkillError) as e:
        tool.run("zoom")
    assert "don't say it opened" in str(e.value)


class FakeInstaller:
    def __init__(self, rows):
        self.rows, self.installed = rows, []

    def search(self, q):
        return self.rows

    def pick(self, q, rows):
        return rows[0] if rows else None

    def install(self, pkg):
        self.installed.append(pkg)


def test_missing_app_is_offered_never_installed(tool, monkeypatch):
    from jarvis.skills import computer
    pm = FakeInstaller([{"name": "Audacity", "id": "Audacity.Audacity", "version": "3.7.1", "source": "winget"},
                        {"name": "Audacity Portable", "id": "x.y", "version": "", "source": "winget"}])
    monkeypatch.setattr(computer, "_winget", lambda: pm)
    monkeypatch.setattr(apps, "open_app", lambda a: (_ for _ in ()).throw(apps.NotInstalled("there's no app called "
                                                                                             "'audacity'")))
    with pytest.raises(SkillError) as e:
        tool.run("audacity")
    msg = str(e.value)
    assert "Audacity.Audacity" in msg and "3.7.1" in msg and "ASK the user" in msg
    assert "install_app with app='Audacity.Audacity'" in msg and "Audacity Portable" in msg
    assert pm.installed == []                                         # an offer only


def test_missing_app_nothing_to_install_or_no_installer(tool, monkeypatch):
    from jarvis.skills import computer
    monkeypatch.setattr(apps, "open_app", lambda a: (_ for _ in ()).throw(apps.NotInstalled("there's no app called "
                                                                                             "'zzz'")))
    monkeypatch.setattr(computer, "_winget", lambda: FakeInstaller([]))
    with pytest.raises(SkillError) as e:
        tool.run("zzz")
    assert "nothing called 'zzz'" in str(e.value)

    def none():
        raise SkillError("no installer")
    monkeypatch.setattr(computer, "_winget", none)
    with pytest.raises(SkillError) as e:
        tool.run("zzz")
    assert "Ask the user if they'd like it installed" in str(e.value)


# ---- closing on a Mac ------------------------------------------------------------------------------------------

class Proc:
    def __init__(self, pid, name):
        self.pid, self.info, self.alive = pid, {"pid": pid, "name": name}, True

    def is_running(self):
        return self.alive

    def cmdline(self):
        return [self.info["name"]]


def test_mac_close_asks_the_app_to_quit(monkeypatch):
    import psutil
    procs = [Proc(5, "Microsoft Word"), Proc(6, "Finder"), Proc(7, "Spotify")]
    monkeypatch.setattr(apps.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: procs)
    monkeypatch.setattr(apps, "_tony_pids", lambda: set())
    quits = []

    def quit_(name):
        quits.append(name)
        procs[0].alive = False
        return True
    monkeypatch.setattr(apps, "mac_quit", quit_)
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    res = apps.close_app("word", sleep=lambda s: None)
    assert quits == ["Microsoft Word"] and res["how"] == "quit" and res["still_running"] == []
    assert apps.app_processes("finder") == []                          # never the Mac's own
    monkeypatch.setattr(apps, "close_app", lambda a, force=False: res)
    assert "quit word (like Cmd+Q)" in CloseApp(SkillContext(memory=None, config={})).run("word")


def test_mac_quit_command():
    seen = []
    assert apps.mac_quit('Bad "Name"', runner=lambda c, **k: seen.append(c) or ok())
    assert seen[0] == ["osascript", "-e", 'quit app "Bad Name"']


# ---- commands on a Mac --------------------------------------------------------------------------------------------

def test_mac_commands_run_in_the_login_shell(monkeypatch):
    monkeypatch.setattr(control, "WIN", False)
    monkeypatch.setattr(control.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(control.Path, "exists", lambda self: True)
    assert control.shell_cmd("brew list", "cmd") == ["/bin/zsh", "-lc", "brew list"]


def test_mac_admin_uses_the_password_box(monkeypatch):
    monkeypatch.setattr(control, "WIN", False)
    monkeypatch.setattr(control, "is_admin", lambda: False)
    monkeypatch.setattr(control.platform, "system", lambda: "Darwin")
    seen = []

    def runner(cmd, **kw):
        seen.append(cmd)
        return ok("done\n")
    code, out = control.run_as_admin('echo "hi there" > /etc/x', "cmd", runner=runner)
    assert (code, out) == (0, "done")
    script = seen[0][2]
    assert seen[0][:2] == ["osascript", "-e"] and script.endswith("with administrator privileges")
    assert '\\"hi there\\"' in script and "/opt/homebrew/bin" in script            # quotes survive; brew found

    def cancelled(cmd, **kw):
        return ok(code=1, stderr="0:120: execution error: User canceled. (-128)")
    assert control.run_as_admin("ls", "cmd", runner=cancelled) == (1223, "the password box on the Mac was cancelled, "
                                                                          "so it didn't run")

    def failed(cmd, **kw):
        return ok(code=1, stderr="0:50: execution error: ls: /nope: No such file or directory (1)")
    assert control.run_as_admin("ls /nope", "cmd", runner=failed) == (1, "ls: /nope: No such file or directory")


def test_linux_admin_says_how(monkeypatch):
    monkeypatch.setattr(control, "WIN", False)
    monkeypatch.setattr(control, "is_admin", lambda: False)
    monkeypatch.setattr(control.platform, "system", lambda: "Linux")
    code, out = control.run_as_admin("ls", "cmd")
    assert code == 1 and "visible=true" in out


# ---- installing with Homebrew ---------------------------------------------------------------------------------------

def test_installer_is_homebrew_on_a_mac(monkeypatch):
    import platform
    from jarvis.skills import computer
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(brew, "available", lambda: True)
    assert computer._winget() is brew
    monkeypatch.setattr(brew, "available", lambda: False)
    with pytest.raises(SkillError) as e:
        computer._winget()
    assert "Homebrew" in str(e.value) and "visible=true" in str(e.value)


def test_brew_search_pick_install(monkeypatch):
    monkeypatch.setattr(brew, "exe", lambda: "/opt/homebrew/bin/brew")
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd[1:])
        assert kw.get("stdin") is not None                                # never waits for typing
        if cmd[1:3] == ["search", "--cask"]:
            return ok("==> Casks\nvlc\nvlc-setup\n")
        if cmd[1:3] == ["search", "--formula"]:
            return ok("==> Formulae\nvlc-cli\n")
        if cmd[1] == "info":
            return ok('{"casks": [{"token": "vlc", "name": ["VLC media player"], "version": "3.0.21"}]}')
        if cmd[1] == "install":
            return ok("==> Installing Cask vlc\n🍺  vlc was successfully installed!")
        return ok(code=1)
    rows = brew.search("vlc", runner=runner)
    pkg = brew.pick("vlc", rows)
    assert pkg == {"name": "VLC media player", "id": "vlc", "version": "3.0.21", "source": "cask"}
    assert brew.install(pkg, runner=runner) == (True, "installed")
    assert calls[-1] == ["install", "--cask", "vlc"]


def test_brew_password_needed_is_explained():
    msg = brew.failure(1, "sudo: a terminal is required to read the password", "install",
                       {"id": "zoom", "source": "cask"})
    assert "visible=true" in msg and "brew install --cask zoom" in msg


# ---- backups to the Mac's clouds ------------------------------------------------------------------------------------

def test_mac_cloud_folders_and_icloud(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)
    for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(k, raising=False)
    cs = tmp_path / "Library" / "CloudStorage"
    (cs / "OneDrive-Personal").mkdir(parents=True)
    (cs / "GoogleDrive-me@example.com" / "My Drive").mkdir(parents=True)
    (tmp_path / "Library" / "Mobile Documents" / "com~apple~CloudDocs").mkdir(parents=True)
    names = [n for n, _ in backup.cloud_folders()]
    assert names == ["OneDrive", "Google Drive", "iCloud Drive"]
    name, folder, cloud = backup.destination("my iCloud")
    assert name == "iCloud Drive" and cloud and folder.parent.name == "com~apple~CloudDocs"
    assert backup.destination("google drive")[1].parent.name == "My Drive"


# ---- starting at login on a Mac -------------------------------------------------------------------------------------

@pytest.fixture
def mac_home(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(autostart.Path, "home", lambda: tmp_path)
    root = tmp_path / "Tony"
    root.mkdir()
    (root / "setup.command").write_text("#!/usr/bin/env bash\n")
    return tmp_path, root


def test_mac_login_agent(mac_home, monkeypatch):
    home, root = mac_home
    assert autostart.supported()
    assert autostart.enable(root)
    plist = home / "Library" / "LaunchAgents" / "com.tony.assistant.plist"
    data = plistlib.loads(plist.read_bytes())
    assert data["ProgramArguments"] == ["/bin/bash", str(root / "setup.command"), "--autostart"]
    assert data["RunAtLoad"] is True and "/opt/homebrew/bin" in data["EnvironmentVariables"]["PATH"]
    monkeypatch.setattr(autostart, "switched_off_in_windows", lambda: False)
    st = autostart.status(root)
    assert st["on"] and st["current"] and not st["blocked"]
    assert autostart.sync({"startup": {"with_windows": True}}, root) == ""      # already right
    assert autostart.sync({"startup": {"with_windows": False}}, root) == "removed" and not plist.exists()


def test_mac_switched_off_is_read_and_undone(mac_home, monkeypatch):
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return ok('disabled services = {\n\t"com.apple.x" => enabled\n\t"com.tony.assistant" => disabled\n}')
    monkeypatch.setattr(autostart.subprocess, "run", run)
    assert autostart.switched_off_in_windows()
    autostart.switch_on_in_windows()
    assert seen[-1][:2] == ["launchctl", "enable"] and seen[-1][2].endswith("/com.tony.assistant")


def test_mac_skill_wording(mac_home, monkeypatch):
    from jarvis.skills.autostart_skill import StartWithWindows
    home, root = mac_home
    monkeypatch.setattr(autostart, "enable", lambda root=None: True)
    monkeypatch.setattr(autostart, "switch_on_in_windows", lambda: None)
    monkeypatch.setattr("jarvis.config.set_user_setting", lambda k, v: None)
    out = StartWithWindows(SkillContext(memory=None, config={})).run("on")
    assert "sign in to your Mac" in out and "Login Items" in out and "Task Manager" not in out


def test_mac_launcher_has_an_autostart_mode():
    root = Path(__file__).resolve().parents[1]
    text = (root / "setup.command").read_text()
    assert text == (root / "setup.sh").read_text()
    assert '"$1" = "--autostart"' in text and "TONY_NO_BROWSER=1" in text
    assert '[ "$TONY_AUTOSTART" != 1 ] && ! "$VENV_PY"' in text               # no key question at login


# ---- "Shall I install it?" ... "yes": the install tool is still offered -------------------------------------------

def test_a_tool_the_result_points_to_is_offered_on_the_next_turn(memory, embedder, monkeypatch):
    from conftest import ScriptedLLM, call
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    from jarvis.skills import computer

    monkeypatch.setattr(apps, "windows_before", lambda: None)
    monkeypatch.setattr(apps, "open_app", lambda a: (_ for _ in ()).throw(apps.NotInstalled("there's no app called "
                                                                                             "'audacity'")))
    monkeypatch.setattr(computer, "_winget", lambda: FakeInstaller([{"name": "Audacity", "id": "Audacity.Audacity",
                                                                     "version": "3.7", "source": "winget"}]))
    llm = ScriptedLLM([call("open_app", '{"app": "audacity"}'), "Audacity isn't installed. Shall I install it?",
                       "ok"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 10)]})
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=3)
    agent.run("open audacity")
    assert "install_app" in agent.recent_skills
    agent.run("yes")
    offered = {t["function"]["name"] if "function" in t else t.get("name") for t in llm.calls[-1]["tools"] or []}
    assert "install_app" in offered
    agent.wait_background(5)
