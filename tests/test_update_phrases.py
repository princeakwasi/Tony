"""'Update Tony' and friends always run the self-update directly (no model that could refuse); restart works too."""
import re

import pytest

from jarvis.skills import SkillContext
from jarvis.skills.update_skill import RESTART_DIRECT, UPDATE_DIRECT, RestartTony


@pytest.mark.parametrize("text", ["Update Tony", "update tony please", "Update", "update now", "Please update.",
                                  "upgrade yourself", "update yourself", "Tony, update yourself", "are you up to date?",
                                  "check for updates", "install the latest version", "get the latest update",
                                  "update to the latest version", "self-update"])
def test_update_requests_go_straight_to_the_updater(text):
    assert re.search(UPDATE_DIRECT, text, re.I), text


@pytest.mark.parametrize("text", ["update my task list", "update the shopping task", "update the blog post",
                                  "any updates on the news?", "what's new", "update my calendar for Friday"])
def test_other_updates_are_left_to_the_model(text):
    assert not re.search(UPDATE_DIRECT, text, re.I), text


def test_direct_answer_runs_the_updater_for_update_tony(memory, embedder, monkeypatch):
    from conftest import ScriptedLLM
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    llm = ScriptedLLM([])          # the model must not be asked at all
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["update_yourself"].run = lambda: "I'm already on the latest version (Stop invented work shifts)."
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    assert a.run("Update Tony") == "I'm already on the latest version (Stop invented work shifts)."
    assert llm.calls == []


def test_restart(monkeypatch):
    for t in ("restart Tony", "restart yourself", "Restart", "reboot yourself"):
        assert re.search(RESTART_DIRECT, t, re.I), t
    assert not re.search(RESTART_DIRECT, "restart my computer", re.I)
    ctx = SkillContext(config={}, memory=None, router=None)
    assert "jarvis dashboard" in RestartTony(ctx).run()          # not started under the supervisor
    fired = []

    class T:
        def __init__(self, delay, fn):
            self.fn = fn

        def start(self):
            self.fn()
    import jarvis.skills.update_skill as us
    monkeypatch.setattr(us.threading, "Timer", T)
    ctx.app = type("A", (), {"restart": lambda self: fired.append(1)})()
    assert "Restarting" in RestartTony(ctx).run() and fired == [1]
