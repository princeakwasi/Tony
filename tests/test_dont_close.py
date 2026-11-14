"""'Open the Blogger dashboard and send me a screenshot' -> Tony closed every Edge window, kept closing after 'Don't close
anything', and asked the user to reopen it. Now: closing only when the user asks; websites open in Tony's Edge window
and are photographed by the browser itself."""
import re

import pytest

from jarvis import channels
from jarvis.agent.loop import hands_back
from jarvis.skills import SkillContext
from jarvis.skills.base import closing_refused


def ctx_with(text):
    c = SkillContext(config={})
    c.user_text = text
    return c


@pytest.mark.parametrize("text", ["Open the blogger dashboard and send me a screen shot", "Don't Close anything",
                                  "Open the dashboard", "I'm not home. Reopen it yourself"])
def test_closing_is_refused_unless_asked(text):
    assert closing_refused(ctx_with(text))


def test_dont_close_is_refused_even_with_the_word_close():
    assert "NOT to close anything" in closing_refused(ctx_with("Don't close anything, just open the dashboard"))


@pytest.mark.parametrize("text", ["close WhatsApp", "close the downloads folder", "force quit chrome", "quit spotify"])
def test_closing_when_asked(text):
    assert closing_refused(ctx_with(text)) is None


def test_every_closing_tool_checks(memory):
    from jarvis.skills.browser_skills import BrowserClose
    from jarvis.skills.processes import KillProcess
    from jarvis.skills.windows import CloseApp, ControlWindow
    c = ctx_with("Open the blogger dashboard and send me a screen shot")
    assert ControlWindow(c).precheck({"action": "close_all"})
    assert ControlWindow(c).precheck({"action": "minimize", "window": "edge"}) is None      # not closing: fine
    assert CloseApp(c).precheck({"app": "edge"}) and KillProcess(c).precheck({"name": "msedge"})
    assert BrowserClose(c).precheck({})


def test_the_agent_tells_the_tools_what_was_asked(memory, embedder):
    from conftest import ScriptedLLM, call
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    llm = ScriptedLLM([call("close_app", '{"app": "edge"}'), "I left everything open."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    agent.run("Don't close anything, open the dashboard")
    result = [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"][0]["content"]
    assert result.startswith("ERROR") and "NOT to close anything" in result


def test_asking_them_to_reopen_is_handing_back():
    assert hands_back("Please reopen the Blogger dashboard in Edge, and I'll capture a screenshot for you.")
    assert hands_back("Open it in Edge and let me know when it's ready.")


def test_a_website_is_opened_in_tonys_edge_and_photographed(tmp_path, monkeypatch):
    from jarvis.skills.sharing import SendScreenshot
    visited, shot, sent = [], [], []

    class Edge:
        def goto(self, url):
            visited.append(url)
            self.cur = {"title": "Posts - Story Hub Entertainment", "url": url, "login": False}
            return self.cur

        def read(self):
            return self.cur

        def screenshot(self, path):
            open(path, "wb").write(b"PNG")
            shot.append(path)
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda c: Edge())
    monkeypatch.setattr("jarvis.skills.sharing._sleep", lambda s: None)
    monkeypatch.setattr("jarvis.skills.blogger_site._sleep", lambda s: None)
    ch = type("C", (), {"send_file": lambda self, p, c="": sent.append(c) or "Telegram", "confirm": lambda s, d: True,
                        "ask": lambda s, q, o: None})()
    channels.use(ch)
    try:
        c = SkillContext(config={"browser": {"mode": "edge"}, "blog": {"blogger_blog_id": "123"},
                                 "python": {"workdir": str(tmp_path)}})
        out = SendScreenshot(c).run(open="the Blogger dashboard")
    finally:
        channels.use(None)
    assert visited == ["https://www.blogger.com/blog/stats/week/123"] and shot      # the stats dashboard
    assert sent[0].startswith("Blogger stats in my Edge window") and "Telegram" in out


def test_folders_and_apps_still_open_as_before():
    from jarvis.skills.sharing import web_target
    c = SkillContext(config={})
    assert web_target(c, "Downloads") is None and web_target(c, "notepad") is None
    assert web_target(c, "command line") is None
    assert web_target(SkillContext(config={"blog": {"blogger_blog_id": "9"}}), "blogger stats").endswith("/stats/week/9")


def test_the_rule_is_in_the_instructions():
    from jarvis.agent.prompts import SYSTEM_PROMPT
    assert "Never close, quit or kill windows" in " ".join(SYSTEM_PROMPT.split())


# ---- 'screenshot of the dashboard' always means Blogger's stats page ----------------------------------------------

def _shot(tmp_path, monkeypatch, **kw):
    from jarvis.skills.sharing import SendScreenshot
    visited, sent = [], []

    class Edge:
        def goto(self, url):
            visited.append(url)
            self.cur = {"title": "Stats - Story Hub", "url": url, "login": False}
            return self.cur

        def read(self):
            return self.cur

        def screenshot(self, path):
            open(path, "wb").write(b"PNG")
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda c: Edge())
    monkeypatch.setattr("jarvis.skills.sharing._sleep", lambda s: None)
    monkeypatch.setattr("jarvis.skills.blogger_site._sleep", lambda s: None)
    ch = type("C", (), {"send_file": lambda self, p, c="": sent.append(c) or "Telegram", "confirm": lambda s, d: True,
                        "ask": lambda s, q, o: None})()
    channels.use(ch)
    try:
        c = SkillContext(config={"browser": {"mode": "edge"}, "blog": {"blogger_blog_id": "777"},
                                 "python": {"workdir": str(tmp_path)}})
        SendScreenshot(c).run(**kw)
    finally:
        channels.use(None)
    return visited, sent


@pytest.mark.parametrize("kw", [{"open": "the dashboard"}, {"window": "dashboard"}, {"window": "blogger dashboard"},
                                {"open": "blogger stats"}, {"open": "viewers"}])
def test_the_dashboard_is_always_the_blogger_stats_page(tmp_path, monkeypatch, kw):
    visited, sent = _shot(tmp_path, monkeypatch, **kw)
    assert visited == ["https://www.blogger.com/blog/stats/week/777"] and len(sent) == 1
    assert sent[0].startswith("Blogger stats in my Edge window")


def test_tonys_own_dashboard_is_not_a_website():
    from jarvis.skills.sharing import web_target
    c = SkillContext(config={"blog": {"blogger_blog_id": "777"}})
    assert web_target(c, "your dashboard") is None and web_target(c, "Tony's dashboard") is None
