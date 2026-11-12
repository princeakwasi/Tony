"""'Just the terminal that's downloading': one window is captured, matched by what the user calls it; if none
matches, Tony is told which windows are open, and never quietly sends the whole screen."""
import pytest

from jarvis import channels
from jarvis.integrations import screen_windows as sw
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError

WINDOWS = [   # front first, as Windows lists them
    {"hwnd": 1, "title": "J.A.R.V.I.S. - Microsoft Edge", "class": "Chrome_WidgetWin_1", "exe": "msedge.exe"},
    {"hwnd": 2, "title": "Windows PowerShell", "class": "ConsoleWindowClass", "exe": "powershell.exe"},
    {"hwnd": 3, "title": "Settings", "class": "ApplicationFrameWindow", "exe": "SystemSettings.exe"},
    {"hwnd": 4, "title": "Command Prompt - ollama  pull qwen2.5:7b-instruct", "class": "ConsoleWindowClass",
     "exe": "cmd.exe"},
    {"hwnd": 5, "title": "Singerhaus Internal — Coffee Cult - Google Chrome", "class": "Chrome_WidgetWin_1",
     "exe": "chrome.exe"},
]


@pytest.mark.parametrize("query,hwnd", [
    ("my current cmd of downloading ollama", 4),
    ("the terminal which is downloading ollama", 4),
    ("the terminal", 2),                       # two terminals, nothing else said: the one in front
    ("cmd", 4),                                # 'cmd' is also the program name
    ("chrome", 5), ("the coffee cult page", 5), ("edge", 1), ("settings", 3)])
def test_match(query, hwnd):
    best, _ = sw.match_window(query, WINDOWS)
    assert best and best["hwnd"] == hwnd, query


def test_no_match():
    assert sw.match_window("notepad", WINDOWS) == (None, [])
    assert sw.match_window("the window", WINDOWS) == (None, [])          # nothing to go on


@pytest.fixture
def fake_windows(monkeypatch):
    captured = []
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(sw, "list_windows", lambda: list(WINDOWS))
    monkeypatch.setattr(sw, "capture", lambda w: captured.append(w["hwnd"]) or b"\x89PNG window")
    import jarvis.skills.vision as vision
    monkeypatch.setattr(vision, "grab_screen", lambda monitor=1: pytest.fail("must not take the whole screen"))
    return captured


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


def ctx(tmp_path):
    return SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=None, router=None)


def test_sends_only_the_named_window_and_says_so(fake_windows, tmp_path):
    from jarvis.skills.sharing import SendScreenshot
    ch = Chan()
    channels.use(ch)
    try:
        out = SendScreenshot(ctx(tmp_path)).run(window="cmd downloading ollama")
    finally:
        channels.use(None)
    assert fake_windows == [4]
    assert "just the window “Command Prompt - ollama  pull qwen2.5:7b-instruct” (cmd)" in out
    assert "never" not in out and "Tell them exactly that" in out
    assert ch.sent[0][1].startswith("Just the window “Command Prompt")


def test_unknown_window_lists_the_open_ones_and_sends_nothing(fake_windows, tmp_path):
    from jarvis.skills.sharing import SendScreenshot
    ch = Chan()
    channels.use(ch)
    try:
        with pytest.raises(SkillError, match="no open window matches 'notepad'.*Command Prompt.*Don't send the whole"):
            SendScreenshot(ctx(tmp_path)).run(window="notepad")
    finally:
        channels.use(None)
    assert ch.sent == [] and fake_windows == []


def test_whole_screen_is_named_as_such(tmp_path, monkeypatch):
    import jarvis.skills.vision as vision
    from jarvis.skills.sharing import SendScreenshot
    monkeypatch.setattr(vision, "grab_screen", lambda monitor=1: b"\x89PNG screen")
    ch = Chan()
    channels.use(ch)
    try:
        out = SendScreenshot(ctx(tmp_path)).run()
    finally:
        channels.use(None)
    assert "Sent a screenshot of your whole screen" in out


def test_not_windows_says_so_instead_of_sending_the_whole_screen(monkeypatch, tmp_path):
    import jarvis.skills.vision as vision
    monkeypatch.setattr(sw, "supported", lambda: False)
    monkeypatch.setattr(vision, "grab_screen", lambda monitor=1: pytest.fail("must not take the whole screen"))
    with pytest.raises(SkillError, match="only capture a single window on Windows"):
        vision.grab("terminal")


def test_look_at_screen_can_look_at_one_window(fake_windows, monkeypatch, tmp_path):
    import jarvis.skills.vision as vision
    monkeypatch.setattr(vision, "ask_vision", lambda router, q, png: "It shows 45% downloaded.")
    monkeypatch.setattr(vision, "_need_router", lambda ctx: object())
    out = vision.LookAtScreen(ctx(tmp_path)).run(question="how far is the download?", window="cmd ollama")
    assert out.startswith("(Looked at just the window “Command Prompt") and "45%" in out and fake_windows == [4]


def test_blank_detection():
    from PIL import Image
    assert sw._blank(Image.new("RGB", (50, 50), (0, 0, 0)))
    img = Image.new("RGB", (50, 50), (0, 0, 0))
    img.putpixel((10, 10), (255, 255, 255))
    assert not sw._blank(img)


def test_listing_off_windows_is_empty_not_an_error():
    if not sw.supported():
        assert sw.list_windows() == []
