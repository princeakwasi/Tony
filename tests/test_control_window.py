"""'Minimise Chrome', 'close the Downloads folder', 'maximise Word', 'minimise everything'."""
import pytest

from jarvis.integrations import screen_windows as sw
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills.windows import ControlWindow

CHROME = {"hwnd": 1, "title": "YouTube - Google Chrome", "class": "Chrome_WidgetWin_1", "exe": "chrome.exe", "minimized": False}
FOLDER = {"hwnd": 2, "title": "Downloads", "class": "CabinetWClass", "exe": "explorer.exe", "minimized": False}
WORD = {"hwnd": 3, "title": "Report.docx - Word", "class": "OpusApp", "exe": "winword.exe", "minimized": True}
TONY = {"hwnd": 4, "title": "C:\\Windows\\system32\\cmd.exe - python -m jarvis dashboard", "class": "ConsoleWindowClass",
        "exe": "python.exe", "minimized": False}
FOLDER2 = {"hwnd": 5, "title": "Downloads", "class": "CabinetWClass", "exe": "explorer.exe", "minimized": False}
TASKBAR = {"hwnd": 6, "title": "Taskbar", "class": "Shell_TrayWnd", "exe": "explorer.exe", "minimized": False}


@pytest.fixture
def desk(monkeypatch):
    done = []
    state = {"wins": [CHROME, FOLDER, WORD, TONY, TASKBAR]}
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(sw, "list_windows", lambda: list(state["wins"]))
    monkeypatch.setattr(sw, "window_action", lambda w, a: done.append((w["hwnd"], a)))
    return done, state


def tool():
    return ControlWindow(SkillContext(config={}))


@pytest.mark.parametrize("action,window,expect", [("minimize", "chrome", (1, "minimize")),
                                                  ("maximize", "word", (3, "maximize")),
                                                  ("restore", "the Downloads folder", (2, "restore")),
                                                  ("close", "Downloads folder", (2, "close")),
                                                  ("focus", "chrome", (1, "focus"))])
def test_one_window(desk, action, window, expect):
    done, _ = desk
    out = tool().run(action=action, window=window)
    assert done == [expect] and out.split()[0] in ("Minimised", "Maximised", "Restored", "Closed", "Brought")


def test_minimise_everything_shows_the_desktop(desk):
    done, _ = desk
    out = tool().run(action="minimize_all")
    assert sorted(done) == [(1, "minimize"), (2, "minimize"), (4, "minimize")]      # Word already was; never the taskbar
    assert "desktop is showing" in out


def test_close_all_leaves_tony_and_the_taskbar(desk):
    done, _ = desk
    out = tool().run(action="close_all")
    assert sorted(done) == [(1, "close"), (2, "close"), (3, "close")] and "left my own windows" in out
    assert "Report.docx" in tool().describe_call({"action": "close_all"}) and "python" not in tool().describe_call(
        {"action": "close_all"})


def test_closing_asks_first_and_minimising_doesnt():
    assert tool().is_risky({"action": "close"}) and tool().is_risky({"action": "close_all"})
    assert not tool().is_risky({"action": "minimize"}) and not tool().is_risky({"action": "minimize_all"})


def test_never_closes_tony_himself(desk):
    done, _ = desk
    with pytest.raises(SkillError, match="switch me off"):
        tool().run(action="close", window="python dashboard")
    assert not done


def test_two_equal_matches_ask_which_before_closing(desk):
    done, state = desk
    state["wins"] = [FOLDER, FOLDER2, CHROME]
    with pytest.raises(SkillError, match="2 windows match"):
        tool().run(action="close", window="downloads")
    assert not done


def test_unknown_window_lists_what_is_open(desk):
    with pytest.raises(SkillError, match="Open windows:.*Chrome"):
        tool().run(action="minimize", window="photoshop")


def test_list(desk):
    out = tool().run(action="list")
    assert "Report.docx" in out and "(minimised)" in out and "Taskbar" not in out


def test_not_windows_says_so(monkeypatch):
    monkeypatch.setattr(sw, "supported", lambda: False)
    with pytest.raises(SkillError, match="only control windows on Windows"):
        tool().run(action="minimize", window="chrome")


@pytest.mark.parametrize("q", ["minimise chrome", "close the downloads folder", "maximize word",
                               "minimize everything", "close that window"])
def test_requests_reach_the_tool(memory, embedder, q):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    assert "control_window" in [s.name for s in reg.select(q, 6)]
