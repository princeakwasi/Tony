"""'Switch to my Gmail tab', 'the second tab', 'the Blogger one': found in Tony's browser, or in the user's own
Chrome/Edge by stepping through the tabs with Ctrl+Tab."""
import pytest

from jarvis.integrations import desktop_tabs
from jarvis.integrations.browser import BrowserError, find_tab, ordinal_tab, tab_score

TABS = [{"n": 1, "title": "Inbox (3) - prince@gmail.com - Gmail", "url": "https://mail.google.com/mail/u/0/#inbox"},
        {"n": 2, "title": "Posts - Ghana Daily - Blogger", "url": "https://www.blogger.com/blog/posts/123"},
        {"n": 3, "title": "Cedi falls against the dollar - BBC News", "url": "https://www.bbc.com/news/world-africa-1"},
        {"n": 4, "title": "YouTube", "url": "https://www.youtube.com/"}]


@pytest.mark.parametrize("which,want", [("my gmail tab", 0), ("go to the email", 0), ("the blogger one", 1),
                                        ("the cedi article", 2), ("bbc", 2), ("switch to youtube", 3),
                                        ("3", 2), ("tab 2", 1), ("the second tab", 1), ("the last tab", 3),
                                        ("first", 0)])
def test_finding_tabs_the_way_people_say_it(which, want):
    assert find_tab(TABS, which) == want


def test_no_match_lists_the_tabs():
    with pytest.raises(BrowserError, match="Open tabs: 1. Inbox"):
        find_tab(TABS, "netflix")


def test_ordinals_dont_exceed_the_tabs():
    assert ordinal_tab("tab 9", 4) is None and ordinal_tab("the tenth tab", 4) is None


def test_browser_suffix_is_removed():
    assert desktop_tabs.tab_title("Inbox (3) - Gmail - Google Chrome") == "Inbox (3) - Gmail"
    assert desktop_tabs.tab_title("Posts - Blogger - Personal - Microsoft​ Edge") == "Posts - Blogger"
    assert desktop_tabs.tab_title("YouTube — Mozilla Firefox") == "YouTube"


class Chrome:
    """A fake Chrome window: Ctrl+Tab moves to the next tab and the window title follows."""

    def __init__(self, titles, exe="chrome.exe", hwnd=10):
        self.titles, self.i, self.exe, self.hwnd, self.presses, self.raised = titles, 0, exe, hwnd, 0, 0

    def window(self):
        return {"hwnd": self.hwnd, "exe": self.exe, "pid": 0, "class": "Chrome_WidgetWin_1",
                "title": f"{self.titles[self.i]} - Google Chrome"}

    def press(self, combo):
        assert combo == "ctrl+tab"
        self.presses += 1
        self.i = (self.i + 1) % len(self.titles)


@pytest.fixture(autouse=True)
def not_tony(monkeypatch):
    monkeypatch.setattr(desktop_tabs, "is_tony_window", lambda w: False)


def run(chrome, which, others=()):
    def lister():
        return [chrome.window(), *others]

    def raise_(w):
        chrome.raised += 1
    return desktop_tabs.switch_to(which, lister=lister, raise_=raise_, press=chrome.press, sleep=lambda s: None)


def test_steps_through_the_users_chrome_tabs_to_the_right_one():
    c = Chrome(["WhatsApp", "Inbox (3) - Gmail", "Portal - MyUni", "YouTube"])
    got = run(c, "my school portal")
    assert got["title"] == "Portal - MyUni" and got["steps"] == 2 and c.presses == 2 and got["browser"] == "Chrome"


def test_the_tab_in_front_needs_no_key_presses():
    c = Chrome(["Inbox (3) - Gmail", "YouTube"])
    assert run(c, "gmail")["steps"] == 0 and c.presses == 0


def test_stops_after_going_round_once():
    c = Chrome(["WhatsApp", "Inbox - Gmail", "YouTube"])
    assert run(c, "netflix") is None and c.presses == 3
    single = Chrome(["Only tab"])
    assert run(single, "netflix") is None and single.presses == 1


def test_other_programs_are_left_alone():
    notepad = {"hwnd": 2, "exe": "notepad.exe", "pid": 0, "class": "Notepad", "title": "notes - Notepad"}
    c = Chrome(["YouTube"])
    assert run(c, "notes", others=[notepad]) is None


def test_switch_tool_falls_back_to_the_users_browser(monkeypatch):
    from jarvis.integrations import screen_windows as sw
    from jarvis.skills import SkillContext
    from jarvis.skills import browser_skills
    from jarvis.skills.browser_skills import BrowserSwitchTab

    class Tonys:
        def switch(self, which):
            raise BrowserError("no tab matches 'gmail'. Open tabs: 1. Blogger")
    monkeypatch.setattr(browser_skills, "get_browser", lambda ctx: Tonys())
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(desktop_tabs, "switch_to", lambda which: {"browser": "Chrome", "title": "Inbox - Gmail",
                                                                  "hwnd": 1, "steps": 1})
    out = BrowserSwitchTab(SkillContext(config={})).run(tab="gmail")
    assert "Inbox - Gmail" in out and "own Chrome window" in out and "look_at_screen" in out


@pytest.mark.parametrize("q", ["switch to my gmail tab", "go to the second tab", "find the blogger tab",
                               "what tabs are open"])
def test_requests_reach_the_tab_tools(memory, embedder, q):
    from jarvis.skills import SkillContext, SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    names = [s.name for s in reg.select(q, 6)]
    assert "browser_switch_tab" in names or "browser_tabs" in names
