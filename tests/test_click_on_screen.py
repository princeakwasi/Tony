"""'Click Stats in the Blogger window': Tony brings it forward, finds Stats with the vision model, clicks it. And
'could you click on Stats yourself' is never the answer."""
import pytest

from conftest import ScriptedLLM, call
from jarvis.agent.loop import hands_back
from jarvis.integrations import pointer
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills.computer import ClickOnScreen

CHROME = {"hwnd": 7, "title": "Posts - Ghana Daily - Blogger - Google Chrome", "class": "Chrome_WidgetWin_1",
          "exe": "chrome.exe", "pid": 1}
THE_REPLY = ("I've sent you a screenshot of the Blogger window, Sir. However, I can't click on the Stats link in your "
             "own browser window directly. Could you click on Stats yourself, and then I'll send you a screenshot of "
             "that page?")


def test_reading_where_the_model_points():
    assert pointer.parse_point('{"found": true, "x": 120, "y": 340, "label": "Stats"}')["x"] == 120
    assert pointer.parse_point('{"box_2d": [300, 100, 380, 140], "label": "Stats"}') == {
        "found": True, "x": 120.0, "y": 340.0, "label": "Stats", "others": 0}
    assert not pointer.parse_point('{"found": false, "label": "a menu is open"}')["found"]
    assert not pointer.parse_point('{"found": true, "x": 1500, "y": 20}')["found"]          # off the picture
    assert not pointer.parse_point("I think it's at the top left")["found"]


def test_the_scale_maps_onto_the_window_on_any_screen():
    assert pointer.to_screen({"x": 500, "y": 500}, (100, 200, 1100, 1200)) == (600, 700)
    assert pointer.to_screen({"x": 0, "y": 0}, (-1920, 0, 0, 1080)) == (-1920, 0)       # a screen left of the laptop


class FakeWin:
    def __init__(self):
        self.raised, self.clicks = [], []

    supported = staticmethod(lambda: True)
    list_windows = staticmethod(lambda: [CHROME])
    match_window = staticmethod(lambda q, wins: (CHROME if "blogger" in q.lower() or "chrome" in q.lower() else None, []))
    wait_for_window = staticmethod(lambda q, before, timeout=0: None)
    is_tony = staticmethod(lambda w: False)
    capture = staticmethod(lambda w: b"PNG")
    _rect = staticmethod(lambda hwnd: (0, 0, 2000, 1000))
    describe = staticmethod(lambda w: "“Posts - Ghana Daily - Blogger” (chrome)")

    def bring_to_front(self, w):
        self.raised.append(w["hwnd"])


class FakeMouse:
    def __init__(self):
        self.clicks = []

    def click(self, x, y, button="left", double=False):
        self.clicks.append((x, y, button, double))


def test_click_finds_and_clicks_in_the_window():
    sw, mouse, asked = FakeWin(), FakeMouse(), []
    got = pointer.click_on(None, "the Stats link", "blogger", ask=lambda q, png: asked.append(q) or
                           '{"found": true, "x": 60, "y": 400, "label": "Stats"}', sw=sw, control=mouse,
                           sleep=lambda s: None)
    assert sw.raised == [7] and mouse.clicks == [(120, 400, "left", False)] and got["clicked"] == "Stats"
    assert '"the Stats link"' in asked[0]


def test_not_visible_means_no_click():
    mouse = FakeMouse()
    with pytest.raises(pointer.PointerError, match="couldn't find 'Stats'.*needs scrolling"):
        pointer.click_on(None, "Stats", "blogger", ask=lambda q, p: '{"found": false, "label": "it needs scrolling"}',
                         sw=FakeWin(), control=mouse, sleep=lambda s: None)
    assert not mouse.clicks


def test_unknown_window_says_so():
    with pytest.raises(pointer.PointerError, match="no open window matches 'excel'"):
        pointer.click_on(None, "Save", "excel", ask=lambda q, p: "{}", sw=FakeWin(), control=FakeMouse(),
                         sleep=lambda s: None)


def test_tool_asks_first_and_says_what_it_clicked(monkeypatch):
    tool = ClickOnScreen(SkillContext(config={}, router=type("R", (), {"chains": {"vision": [1]}})()))
    assert tool.risky and tool.describe_call({"target": "Stats", "window": "blogger"}) == "click Stats in blogger"
    monkeypatch.setattr(pointer, "click_on", lambda *a, **k: {"clicked": "Stats", "where": "the Blogger window",
                                                              "at": (1, 2), "after": "Stats - Blogger", "others": 0})
    out = tool.run(target="Stats", window="blogger")
    assert "Clicked “Stats” in the Blogger window" in out and "Stats - Blogger" in out


def test_no_vision_model_is_explained():
    with pytest.raises(SkillError, match="no vision model"):
        ClickOnScreen(SkillContext(config={}, router=None)).run(target="Stats")


def test_could_you_click_it_yourself_is_caught():
    assert hands_back(THE_REPLY)
    assert hands_back("Can you click the OK button for me?")
    assert not hands_back("Would you like me to click on Stats next?")
    assert not hands_back("I clicked Stats and sent you the screenshot.")


def test_agent_is_sent_back_to_click(memory, embedder):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    llm = ScriptedLLM([call("send_screenshot", '{"window": "blogger"}'), THE_REPLY, "Clicked Stats and sent it."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["send_screenshot"].run = lambda **k: "Sent a screenshot of the Blogger window to the user on Telegram."
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    answer = agent.run("click on stats in the blogger window and send me a screenshot")
    note = llm.calls[2]["messages"][-1]["content"]
    assert "click_on_screen" in note and "don't ask the user to click" in note
    assert "click_on_screen" in {t["function"]["name"] for t in llm.calls[2]["tools"]}
    assert "Clicked Stats" in answer


@pytest.mark.parametrize("q", ["click on stats in the blogger window", "click the save button in word",
                               "double click the folder on the desktop"])
def test_requests_reach_the_tool(memory, embedder, q):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    assert "click_on_screen" in [s.name for s in reg.select(q, 6)]
