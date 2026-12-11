"""'Install VLC', 'uninstall WinRAR', 'run this in PowerShell (as administrator)', 'restart the laptop', 'volume to
30%', 'type hello in Notepad': Tony does it at the user's word, asking first for anything that changes something."""
from types import SimpleNamespace

import pytest

from jarvis.integrations import control, winget
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills.computer import ComputerPower, InstallApp, KeyboardInput, ListInstalledApps, SoundAndScreen, UninstallApp
from jarvis.skills.shell import Shell

SEARCH = """   - \r   \\ \r
Name                 Id                        Version     Match         Source
-------------------------------------------------------------------------------
VLC media player     VideoLAN.VLC              3.0.21                    winget
VLC UWP              XPDM1ZW6815MQM            Unknown                   msstore
VLC Nightly          VideoLAN.VLC.Nightly      4.0.0       Tag: vlc      winget
"""
LIST = """Name                       Id                         Version       Available Source
-----------------------------------------------------------------------------------------
WinRAR 7.01 (64-bit)       RARLab.WinRAR              7.01.0        7.10      winget
Zoom Workplace             Zoom.Zoom                  6.2.0                   winget
Python 3.12.4 (64-bit)     Python.Python.3.12         3.12.4                  winget
"""


class Runner:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        code, out = self.replies.pop(0) if self.replies else (0, "")
        return SimpleNamespace(returncode=code, stdout=out, stderr="")


def test_winget_tables_are_read_by_column():
    rows = winget.parse_table(winget.clean(SEARCH))
    assert rows[0] == {"name": "VLC media player", "id": "VideoLAN.VLC", "version": "3.0.21", "match": "",
                       "source": "winget"}
    assert rows[2]["match"] == "Tag: vlc"
    assert winget.pick("vlc", rows)["id"] == "VideoLAN.VLC"
    assert winget.pick("vlc media player", rows)["id"] == "VideoLAN.VLC"
    assert winget.pick("WinRAR", winget.parse_table(LIST))["id"] == "RARLab.WinRAR"


def test_install_tries_per_user_first_then_whole_computer():
    r = Runner([(1, "No applicable installer found; see logs for more details. scope"), (0, "Successfully installed")])
    ok, what = winget.install({"id": "VideoLAN.VLC", "name": "VLC", "source": "winget"}, runner=r)
    assert ok and what == "installed"
    assert "--scope" in r.calls[0] and "user" in r.calls[0] and "--scope" not in r.calls[1]
    assert "--silent" in r.calls[0] and "--accept-package-agreements" in r.calls[0]


def test_already_installed_and_admin_click_needed_are_told_plainly():
    ok, what = winget.install({"id": "X", "name": "X"}, runner=Runner([(1, "Found an existing package already installed.")]))
    assert ok and what == "it was already installed"
    ok, what = winget.install({"id": "X", "name": "X"}, runner=Runner([(124, ""), (124, "")]))
    assert not ok and "nobody clicked Yes" in what


@pytest.fixture
def wg(monkeypatch):
    monkeypatch.setattr(winget, "available", lambda: True)
    calls = []

    def fake_run(args, timeout=0, runner=None):
        calls.append(args)
        if args[0] == "search":
            return 0, SEARCH
        if args[0] == "list":
            return 0, LIST
        return 0, "Successfully done"
    monkeypatch.setattr(winget, "run", fake_run)
    return calls


def test_install_tool_shows_the_exact_package_in_the_approval(wg):
    tool = InstallApp(SkillContext(config={}))
    assert tool.risky
    assert tool.describe_call({"app": "VLC"}) == "install VLC media player (package VideoLAN.VLC, version 3.0.21, from winget)"
    assert tool.run(app="VLC").startswith("VLC media player is installed.")
    assert ["install", "--id", "VideoLAN.VLC"] == wg[-1][:3]


def test_uninstall_tool(wg):
    tool = UninstallApp(SkillContext(config={}))
    assert "UNINSTALL WinRAR 7.01 (64-bit)" in tool.describe_call({"app": "winrar"})
    assert tool.run(app="winrar") == "WinRAR 7.01 (64-bit) is uninstalled."
    with pytest.raises(SkillError, match="would break me"):
        tool.run(app="Python")
    from jarvis.skills.computer import NEEDED
    assert NEEDED.search("Git.Git") and NEEDED.search("Python 3.12.4 (64-bit)") and not NEEDED.search("Zoom Workplace")
    assert "Zoom Workplace" in ListInstalledApps(SkillContext(config={})).run()


def test_no_winget_says_how_to_get_it(monkeypatch):
    monkeypatch.setattr(winget, "available", lambda: False)
    with pytest.raises(SkillError, match="App Installer"):
        InstallApp(SkillContext(config={})).run(app="vlc")


# ---- commands --------------------------------------------------------------------------------------------------------

def test_powershell_and_cmd_are_run_the_right_way(monkeypatch):
    monkeypatch.setattr(control, "WIN", True)
    assert control.shell_cmd("Get-Process", "powershell")[:5] == ["powershell", "-NoProfile", "-NonInteractive",
                                                                  "-ExecutionPolicy", "Bypass"]
    assert control.shell_cmd("dir", "cmd") == 'cmd.exe /d /s /c "dir"'


def test_run_shell_asks_says_where_and_runs(monkeypatch):
    got = []
    monkeypatch.setattr(control, "run_command", lambda c, s, timeout=120: got.append((c, s)) or (0, "ok output"))
    tool = Shell(SkillContext(config={}))
    assert tool.risky
    assert tool.describe_call({"command": "ipconfig", "shell": "powershell"}) == "run in PowerShell:  ipconfig"
    assert "AS ADMINISTRATOR" in tool.describe_call({"command": "sfc /scannow", "as_admin": True})
    assert tool.run(command="ipconfig", shell="powershell") == "exit=0\nok output" and got == [("ipconfig", "powershell")]


def test_admin_refused_click_is_reported(monkeypatch):
    monkeypatch.setattr(control, "run_as_admin", lambda c, s, timeout=300: (1223, "Windows asked 'allow this app to make "
                                                                            "changes?' on the laptop and it wasn't allowed"))
    with pytest.raises(SkillError, match="allow this app"):
        Shell(SkillContext(config={})).run(command="sfc /scannow", as_admin=True)


def test_a_real_command_runs_and_long_ones_time_out():
    code, out = control.run_command("echo hello-from-tony", "cmd", 30)
    assert code == 0 and "hello-from-tony" in out
    code, out = control.run_command("sleep 5", "cmd", 1)
    assert code == 124 and "still running" in out


# ---- power, sound, keyboard ------------------------------------------------------------------------------------------

def test_power_asks_and_warns_except_lock():
    tool = ComputerPower(SkillContext(config={}))
    assert not tool.is_risky({"action": "lock"}) and tool.is_risky({"action": "restart"})
    assert "RESTART the computer in 60 seconds" in tool.describe_call({"action": "restart"})
    assert "I stop too" in tool.describe_call({"action": "shutdown", "delay_seconds": 60})


def test_power_commands(monkeypatch):
    monkeypatch.setattr(control.platform, "system", lambda: "Windows")
    r = Runner([(0, "")] * 3)
    control.power("restart", 120, runner=r)
    control.power("cancel", runner=r)
    control.power("lock", runner=r)
    assert r.calls[0][:4] == ["shutdown", "/r", "/t", "120"] and r.calls[1] == ["shutdown", "/a"]
    assert r.calls[2] == ["rundll32.exe", "user32.dll,LockWorkStation"]


def test_volume_set_presses_the_volume_keys(monkeypatch):
    monkeypatch.setattr(control, "WIN", True)
    pressed = []
    monkeypatch.setattr(control, "press", lambda k, sleep=None: pressed.append(k))
    assert control.volume("set", 30) == "set the volume to about 30%"
    assert pressed.count("volumedown") == 50 and pressed.count("volumeup") == 15
    assert SoundAndScreen(SkillContext(config={})).run(what="volume", action="mute") == "Toggled mute."


def test_keyboard_types_into_the_named_window(monkeypatch):
    from jarvis.integrations import screen_windows as sw
    note = {"hwnd": 5, "title": "Untitled - Notepad", "class": "Notepad", "exe": "notepad.exe"}
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(sw, "list_windows", lambda: [note])
    raised, typed, keys = [], [], []
    monkeypatch.setattr(sw, "bring_to_front", raised.append)
    monkeypatch.setattr(control, "type_text", typed.append)
    monkeypatch.setattr(control, "press", keys.append)
    monkeypatch.setattr("time.sleep", lambda s: None)
    tool = KeyboardInput(SkillContext(config={}))
    out = tool.run(window="notepad", text="hello", keys="ctrl+s")
    assert raised == [note] and typed == ["hello"] and keys == ["ctrl+s"] and "Notepad" in out
    assert tool.risky and "type “hello” and press ctrl+s in notepad" == tool.describe_call(
        {"window": "notepad", "text": "hello", "keys": "ctrl+s"})


def test_key_names():
    assert control.VK["ctrl"] == 0x11 and control.VK["f4"] == 0x73


@pytest.mark.parametrize("q,tool", [("install vlc", "install_app"), ("uninstall winrar", "uninstall_app"),
                                    ("run ipconfig in powershell", "run_shell"),
                                    ("run this command in command prompt: dir", "run_shell"),
                                    ("restart my laptop", "computer_power"), ("set the volume to 30", "sound_and_screen"),
                                    ("type hello in notepad", "keyboard_input")])
def test_requests_reach_the_tools(memory, embedder, q, tool):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    assert tool in [s.name for s in reg.select(q, 6)]
