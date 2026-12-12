"""Signed-in sites (work rota, dashboards): Tony uses the browser, never asks for cookies or passwords."""
import json

import pytest

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.agent import Agent
from jarvis.agent.loop import asks_for_credentials
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillError

COOKIE_REPLY = ("Sir, to pull the schedule directly from the dashboard I need one of the following:\n"
                "1. **A session cookie** - the value of the cookie that keeps you logged in.")


def test_credential_requests_are_recognised():
    assert asks_for_credentials(COOKIE_REPLY)
    assert asks_for_credentials("Please give me your password and I'll log in.")
    assert asks_for_credentials("If you paste the cookie value here I can fetch it.")
    for ok in ("Never share your password with anyone.", "You don't need to send any cookie.",
               "You work Tue 17 Nov 07:00-15:00.", "Paste the table here if you like."):
        assert not asks_for_credentials(ok), ok


def _registry(memory, embedder, cfg=None):
    router = Router({"chat": [], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    return SkillRegistry.discover(SkillContext(config=cfg or {}, memory=memory, router=router), embedder)


@pytest.mark.parametrize("q", ["list the days I have work on my Singerhaus dashboard",
                               "I have logged in now, tell me the days I work this week",
                               "check the tab I have open and tell me my shifts"])
def test_work_site_requests_get_the_browser_tools(memory, embedder, q):
    names = {s.name for s in _registry(memory, embedder).select(q, 5)}
    assert {"browser_tabs", "browser_switch_tab", "browser_read", "browser_look", "open_edge_window"} <= names


def test_cookie_reply_is_redone_with_the_browser(memory, embedder):
    llm = ScriptedLLM([COOKIE_REPLY, call("browser_tabs", "{}"), "You work Tue 17 Nov and Thu 19 Nov."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={"browser": {"mode": "edge"}}, memory=memory, router=router), embedder)
    reg.skills["browser_tabs"].run = lambda: "Open tabs:\n1. Singerhaus - Dienstplan"
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, channels.confirm, learn=False)
    shown = []
    assert a.run("what's for dinner", stream=shown.append) == "You work Tue 17 Nov and Thu 19 Nov."
    note = llm.calls[1]["messages"][-1]["content"]
    assert "Never do that" in note and "browser_switch_tab" in note       # edge mode: read the tab
    assert any(t["function"]["name"] == "browser_tabs" for t in llm.calls[1]["tools"])   # tools added for the retry
    assert "Correction" in "".join(shown)                                  # a streamed bad reply is retracted


def test_cookie_reply_in_private_mode_points_to_edge_window(memory, embedder):
    llm = ScriptedLLM([COOKIE_REPLY, COOKIE_REPLY])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, channels.confirm, learn=False)
    a.run("list my work days")
    assert "open_edge_window" in llm.calls[1]["messages"][-1]["content"]
    assert len(llm.calls) == 2                                            # corrected once, never loops


def test_fetch_page_spots_login_walls(monkeypatch):
    from jarvis.skills import web

    class R:
        def __init__(self, url, html, code=200):
            self.url, self.text, self.status_code = url, html, code

        def raise_for_status(self):
            pass
    pages = {"a": R("https://work.example/login?next=/rota", "<p>Welcome</p>"),
             "b": R("https://work.example/rota", '<form><input name=u><input type="password"></form><p>Sign in</p>'),
             "c": R("https://work.example/rota", "", 401),
             "d": R("https://news.example/story", '<input type=password>' + "<p>" + "long article text " * 200 + "</p>")}
    monkeypatch.setattr(web.httpx, "get", lambda url, **k: pages[url[-1]])
    fp = web.FetchPage(SkillContext(config={}, memory=None, router=None))
    for key in "abc":
        with pytest.raises(SkillError, match="needs a sign-in"):
            fp.run(f"https://x/{key}")
    assert "long article text" in fp.run("https://x/d")


def test_open_edge_window_switches_tony_to_edge(monkeypatch, tmp_path):
    import jarvis.config as config
    import jarvis.integrations.browser as br
    from jarvis.skills.browser_skills import OpenEdgeWindow
    saved, launched = {}, []
    monkeypatch.setattr(config, "set_user_setting", lambda k, v: saved.update({k: v}))
    monkeypatch.setattr(br, "debug_port_up", lambda port: False)
    monkeypatch.setattr(br, "find_edge", lambda c="": "msedge.exe")
    monkeypatch.setattr(br, "launch_edge", lambda exe, port, prof, url="", name="Edge": launched.append(url))

    class Old:
        closed = False

        def close(self):
            Old.closed = True
    ctx = SkillContext(config={"browser": {"mode": "private", "edge_profile_dir": str(tmp_path)}}, memory=None, router=None)
    ctx._browser = Old()
    out = OpenEdgeWindow(ctx).run("work.example/rota")
    assert saved == {"browser.mode": "edge"} and ctx.config["browser"]["mode"] == "edge"
    assert Old.closed and ctx._browser is None and launched == ["https://work.example/rota"]
    assert "sign in" in out and "cookies" in out
