"""'Open my Downloads folder and send me a screenshot' / 'open the command line, run dir and screenshot it': Tony opens
it, waits for THAT window, and sends a picture of only that window (never the browser / whole screen instead)."""
import pytest

from jarvis import channels
from jarvis.integrations import opener, screen_windows as sw
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills import sharing
from jarvis.skills.sharing import OpenFolder, SendScreenshot

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
EDGE = {"hwnd": 1, "title": "Blogger - Tony - Microsoft Edge", "class": "Chrome_WidgetWin_1", "exe": "msedge.exe",
        "minimized": False}


class Chan:
    def __init__(self):
        self.sent = []

    def confirm(self, d):
        return True

    def ask(self, q, o):
        return None

    def send_file(self, path, caption=""):
        self.sent.append((path, caption))
        return "Telegram"


class Desktop:
    """A fake Windows desktop: windows appear a moment after something is opened."""

    def __init__(self, monkeypatch, appears=None, after_polls=2, windows_ok=True):
        self.windows, self.appears, self.polls, self.after = [EDGE], appears, 0, after_polls
        self.captured, self.raised, self.opened = [], [], []
        monkeypatch.setattr(sw, "supported", lambda: windows_ok)
        monkeypatch.setattr(sw, "list_windows", self.list)
        monkeypatch.setattr(sw, "capture", lambda w: self.captured.append(w) or PNG)
        monkeypatch.setattr(sw, "bring_to_front", lambda w: self.raised.append(w))
        monkeypatch.setattr(sw.time, "sleep", lambda s: None)
        monkeypatch.setattr(sharing, "_sleep", lambda s: None)
        monkeypatch.setattr(opener, "open_folder", lambda p: self.opened.append(("folder", p)) or f"{p.name} explorer")
        monkeypatch.setattr(opener, "open_terminal", lambda c="", folder=None: self.opened.append(("terminal", c))
                            or f"{opener.WINDOW_TITLE} terminal")

    def list(self):
        if self.opened and self.appears:
            self.polls += 1
            if self.polls > self.after and self.appears not in self.windows:
                self.windows = [self.appears] + self.windows       # a new window comes up on top
        return list(self.windows)


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    import jarvis.skills.vision as vision
    monkeypatch.setattr(vision, "grab_screen", lambda monitor=1: PNG)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Downloads").mkdir()
    ch = Chan()
    channels.use(ch)
    yield SkillContext(config={"python": {"workdir": str(tmp_path / "ws")}, "files": {"allowed_dirs": [str(tmp_path)]}},
                       memory=None, router=None), ch, tmp_path
    channels.use(None)


def explorer(title="Downloads", hwnd=7):
    return {"hwnd": hwnd, "title": title, "class": "CabinetWClass", "exe": "explorer.exe", "minimized": False}


def test_open_a_folder_and_send_only_that_window(ctx, monkeypatch):
    c, ch, home = ctx
    d = Desktop(monkeypatch, appears=explorer())
    out = SendScreenshot(c).run(open="my Downloads folder")
    assert d.opened == [("folder", home / "Downloads")]
    assert d.captured == [explorer()] and d.raised == [explorer()]            # Downloads, not the Edge window
    assert "just that window" in out and "Downloads" in ch.sent[0][1]


def test_command_line_runs_the_command_and_captures_it(ctx, monkeypatch):
    c, ch, _ = ctx
    console = {"hwnd": 9, "title": f"{opener.WINDOW_TITLE} - dir", "class": "ConsoleWindowClass", "exe": "cmd.exe",
               "minimized": False}
    d = Desktop(monkeypatch, appears=console)
    out = SendScreenshot(c).run(open="command line", command="dir")
    assert d.opened == [("terminal", "dir")] and d.captured == [console]
    assert "the command line (running: dir)" in out
    assert SendScreenshot(c).is_risky({"command": "dir"}) and not SendScreenshot(c).is_risky({"open": "Downloads"})
    assert "run  dir" in SendScreenshot(c).describe_call({"open": "command line", "command": "dir"})


def test_a_command_alone_means_the_command_line(ctx, monkeypatch):
    c, ch, _ = ctx
    console = {"hwnd": 9, "title": opener.WINDOW_TITLE, "class": "ConsoleWindowClass", "exe": "cmd.exe", "minimized": False}
    d = Desktop(monkeypatch, appears=console)
    SendScreenshot(c).run(command="ipconfig")
    assert d.opened == [("terminal", "ipconfig")]


def test_the_new_window_wins_over_an_old_one_with_the_same_name(ctx, monkeypatch):
    c, ch, _ = ctx
    d = Desktop(monkeypatch, appears=explorer(hwnd=8))
    d.windows = [EDGE, explorer(hwnd=3)]                        # Downloads was already open somewhere behind Edge
    SendScreenshot(c).run(open="Downloads")
    assert d.captured[0]["hwnd"] == 8


def test_an_already_open_folder_is_brought_forward(ctx, monkeypatch):
    c, ch, _ = ctx
    d = Desktop(monkeypatch, appears=None)
    d.windows = [EDGE, explorer(hwnd=3)]                        # Explorer just reuses the open window
    SendScreenshot(c).run(open="Downloads")
    assert d.captured[0]["hwnd"] == 3 and d.raised[0]["hwnd"] == 3


def test_no_window_means_no_picture_not_the_whole_screen(ctx, monkeypatch):
    c, ch, _ = ctx
    d = Desktop(monkeypatch, appears=None)
    monkeypatch.setattr(sw.time, "monotonic", iter(range(0, 10000, 5)).__next__)
    with pytest.raises(SkillError, match="won't send the whole screen"):
        SendScreenshot(c).run(open="Downloads")
    assert not ch.sent and not d.captured


def test_missing_and_private_folders_are_refused(ctx, monkeypatch):
    c, ch, home = ctx
    Desktop(monkeypatch)
    with pytest.raises(SkillError, match="no folder or file"):
        SendScreenshot(c).run(open="C:/does/not/exist")
    (home / ".jarvis").mkdir()
    with pytest.raises(SkillError, match="off-limits"):
        SendScreenshot(c).run(open=str(home / ".jarvis"))
    assert not ch.sent


def test_on_a_mac_it_says_honestly_it_is_the_whole_screen(ctx, monkeypatch):
    c, ch, _ = ctx
    Desktop(monkeypatch, windows_ok=False)
    out = SendScreenshot(c).run(open="Downloads")
    assert "whole screen, with the folder" in out and ch.sent


def test_open_folder_on_its_own(ctx, monkeypatch):
    c, ch, home = ctx
    d = Desktop(monkeypatch)
    assert "Opened" in OpenFolder(c).run("Downloads") and d.opened == [("folder", home / "Downloads")]


def test_known_folder_names():
    from pathlib import Path
    assert opener.folder_path("Downloads") in (None, Path.home() / "Downloads")
    assert opener.folder_path("definitely-not-a-folder-xyz") is None


@pytest.mark.parametrize("q", ["Open my downloads folder and send me a screenshot of it",
                               "open command line and screenshot what is in the folder",
                               "open the TonyApps folder and send me a picture of the folder"])
def test_the_request_reaches_the_screenshot_tool(memory, embedder, tmp_path, q):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}}, memory=memory,
                                              router=None), embedder)
    assert "send_screenshot" in [s.name for s in reg.select(q, 8)]
