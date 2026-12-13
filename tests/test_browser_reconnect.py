"""A broken browser connection (Edge closed/crashed/updated, a hung page) repairs itself instead of leaving Tony
stuck for the rest of the session and asking the user to read the page for him."""
import threading

import pytest

from conftest import ScriptedLLM
from jarvis.agent import Agent
from jarvis.agent.loop import hands_back
from jarvis.integrations.browser import Browser, BrowserError, lost_connection
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry


class FakeThreadBrowser(Browser):
    """The real _call/_ensure/reset machinery; only the Playwright thread is faked. `plan[gen]` says how that
    connection behaves: "ok", "closed" (every step fails as disconnected), "start_fails", "stuck"."""

    def __init__(self, tmp_path, plan):
        super().__init__(tmp_path / "prof", mode="edge")
        self._sleep = lambda s: None          # don't actually wait during backoff in tests
        self.plan, self.gens, self.release = plan, [], threading.Event()

    def _loop(self, q, ready, gen):
        self.gens.append(gen)
        how = self.plan[min(gen, len(self.plan) - 1)]
        if how == "start_fails":
            if gen == self._gen:
                self._err = RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")
            ready.set()
            return
        ready.set()
        while True:
            item = q.get()
            if item is None:
                break
            fn, box = item[:2]                       # (fn, box, lane)
            try:
                if how == "closed":
                    raise RuntimeError("Target page, context or browser has been closed")
                if how == "stuck":
                    self.release.wait(5)
                    continue
                box["result"] = fn(f"page-of-connection-{gen}")
            except Exception as e:
                box["error"] = e
            finally:
                box["done"].set()


def test_a_closed_browser_reconnects_and_the_read_succeeds(tmp_path):
    b = FakeThreadBrowser(tmp_path, ["closed", "ok"])
    assert b._call(lambda page: page) == "page-of-connection-1"
    assert b.gens == [0, 1] and b.reconnected


def test_a_failed_start_isnt_permanent_any_more(tmp_path):
    b = FakeThreadBrowser(tmp_path, ["start_fails", "ok"])
    assert b._call(lambda page: "read it") == "read it"


def test_a_hung_page_is_abandoned_for_a_fresh_connection(tmp_path):
    b = FakeThreadBrowser(tmp_path, ["stuck", "ok"])
    try:
        assert b._call(lambda page: page, timeout=0.3) == "page-of-connection-1"
    finally:
        b.release.set()


def test_clicks_are_not_repeated_blindly(tmp_path):
    b = FakeThreadBrowser(tmp_path, ["closed", "ok"])
    with pytest.raises(BrowserError, match="may not have happened"):
        b._call(lambda page: "clicked", retry=False)
    assert b._call(lambda page: page) == "page-of-connection-1"       # and the next step works


def test_page_problems_are_not_mistaken_for_a_broken_connection(tmp_path):
    b = FakeThreadBrowser(tmp_path, ["ok"])

    def no_button(page):
        raise BrowserError("no element numbered 12 on this page")
    with pytest.raises(BrowserError, match="numbered 12"):
        b._call(no_button)
    assert b.gens == [0]


def test_if_reconnecting_doesnt_help_it_says_what_to_do(tmp_path):
    b = FakeThreadBrowser(tmp_path, ["closed", "closed"])
    with pytest.raises(BrowserError, match="reconnecting didn't fix it.*run fix_problems"):
        b._call(lambda page: page)


def test_connection_errors_are_recognised():
    for e in ("Browser has been disconnected", "connect ECONNREFUSED 127.0.0.1:9222", "Target closed",
              "the browser took too long to answer (the page may be stuck)", "browser unavailable: boom"):
        assert lost_connection(Exception(e)), e
    assert not lost_connection(Exception("no tab matches 'work'"))


def test_reopening_edge_lets_go_of_the_dead_connection(monkeypatch, tmp_path):
    import jarvis.integrations.browser as br
    from jarvis.skills.browser_skills import OpenEdgeWindow
    monkeypatch.setattr(br, "find_edge", lambda c="": "msedge.exe")
    monkeypatch.setattr(br, "launch_edge", lambda *a, **k: None)
    ctx = SkillContext(config={"browser": {"mode": "edge", "edge_profile_dir": str(tmp_path)}}, memory=None, router=None)
    resets = []
    ctx._browser = type("Old", (), {"reset": lambda self: resets.append(1)})()
    OpenEdgeWindow(ctx).run()
    assert resets == [1]


# ---- "could you please check the schedule yourself?" --------------------------------------------------------------

THE_REPLY = ("I apologize, Sir. It seems my connection to the browser is still struggling to stay open. Since I can't "
             "reach the page directly right now, could you please check the schedule yourself in that window? If you "
             "can see the dates and shifts, just let me know what they are, and I'll make sure they're saved "
             "correctly for you.")


def test_handing_the_page_back_is_recognised():
    assert hands_back(THE_REPLY)
    assert hands_back("Could you tell me what the page says?")
    assert not hands_back("Your shifts this week: Mon 12 Nov 08:00-16:00.")
    assert not hands_back("Let me know if you want them added to your calendar.")


def test_agent_tries_again_instead_of_asking_the_user(memory, embedder):
    llm = ScriptedLLM([THE_REPLY, "I couldn't open your work page: Edge didn't start. Fix: restart me."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    answer = agent.run("what are my shifts this week?")
    assert "check the schedule yourself" not in answer
    note = llm.calls[1]["messages"][-1]["content"]
    assert "don't ask the user to click, open or read" in note
    offered = {t["function"]["name"] for t in llm.calls[1]["tools"]}
    assert {"browser_tabs", "browser_switch_tab", "browser_read"} <= offered
