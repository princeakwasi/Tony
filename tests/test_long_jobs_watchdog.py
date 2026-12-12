"""Long jobs carry on past the step limit while they're getting somewhere; a stuck tool is given up on."""
import os
import threading
import time

import pytest
import yaml

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.agent import Agent
from jarvis.agent.watchdog import Stuck, run_watched
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import Skill, SkillError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAST = dict(tick=0.02)


# ---- the watchdog itself ----

def test_a_quick_tool_is_untouched():
    assert run_watched(lambda: "done", "t", note_after=1, give_up_after=2, may_give_up=True, **FAST) == "done"

    def bad():
        raise SkillError("nope")
    with pytest.raises(SkillError, match="nope"):
        run_watched(bad, "t", note_after=1, give_up_after=2, may_give_up=True, **FAST)


def test_a_stuck_tool_is_given_up_on_and_said():
    said, hang = [], threading.Event()
    with pytest.raises(Stuck, match="got stuck.*don't run it again"):
        run_watched(lambda: hang.wait(5), "browser_read", note_after=0.05, give_up_after=0.2, may_give_up=True,
                    progress=said.append, what="reading the page", **FAST)
    hang.set()
    assert said[0].startswith("still working on reading the page") and said[-1].startswith("⚠️ reading the page got stuck")


def test_an_approved_action_is_never_cut_off():
    said = []
    out = run_watched(lambda: time.sleep(0.4) or "published", "blog_publish", note_after=0.05, give_up_after=0.1,
                      may_give_up=False, progress=said.append, **FAST)
    assert out == "published" and said and said[0].startswith("still working on blog_publish")


def test_waiting_for_the_user_doesnt_count():
    def asks():
        with channels.waiting_on_user():
            time.sleep(0.5)
        return "answered"
    assert run_watched(asks, "ask_user", note_after=0, give_up_after=0.2, may_give_up=True, **FAST) == "answered"


def test_a_question_through_the_channel_pauses_the_clock():
    class Slow:
        def confirm(self, d):
            return True

        def ask(self, q, o):
            time.sleep(0.5)
            return "yes"

    channels.use(Slow())
    try:
        out = run_watched(lambda: channels.ask("ok?", []), "t", note_after=0, give_up_after=0.2, may_give_up=True,
                          **FAST)
    finally:
        channels.use(None)
    assert out == "yes"                                    # the channel was seen in the tool's thread, too


def test_saying_stop_ends_the_wait():
    stop, hang = threading.Event(), threading.Event()
    threading.Timer(0.1, stop.set).start()
    with pytest.raises(Stuck, match="said stop"):
        run_watched(lambda: hang.wait(5), "t", note_after=0, give_up_after=0, may_give_up=False, stop=stop, **FAST)
    hang.set()


# ---- inside the agent ----

class Hangs(Skill):
    name = "check_site"
    description = "Check the site."
    gate = threading.Event()

    def run(self) -> str:
        self.gate.wait(10)
        return "site is up"


class RiskySlow(Skill):
    name = "send_report"
    description = "Send the report."
    risky = True

    def run(self) -> str:
        time.sleep(1.5)
        return "report sent"


class FixDraft(Skill):
    name = "fix_draft"
    description = "Fix one draft by number."
    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    fixed: list = []

    def run(self, n: int) -> str:
        if n < 0:
            raise SkillError("no such draft")
        self.fixed.append(n)
        return f"draft {n} fixed"


def make(memory, embedder, llm, **attrs):
    ctx = SkillContext(memory=memory)
    reg = SkillRegistry([Hangs(ctx), RiskySlow(ctx), FixDraft(ctx)], embedder)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 10)]})
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=20, **{k: v for k, v in attrs.items()
                                                                           if k == "max_steps"})
    for k, v in attrs.items():
        if k != "max_steps":
            setattr(agent, k, v)
    return agent


def tools_seen(llm, i):
    return [m["content"] for m in llm.calls[i]["messages"] if m["role"] == "tool"]


def test_agent_answers_when_a_tool_hangs(memory, embedder):
    llm = ScriptedLLM([call("check_site"), "The site check got stuck, Sir."])
    agent = make(memory, embedder, llm, tool_note_after=0.1, tool_give_up_after=0.3)
    said = []
    t0 = time.monotonic()
    try:
        assert agent.run("check the site", progress=said.append) == "The site check got stuck, Sir."
    finally:
        Hangs.gate.set()
        agent.wait_background(5)
    assert time.monotonic() - t0 < 5
    assert "got stuck" in tools_seen(llm, 1)[0]
    assert any(s.startswith("⚠️") for s in said)


def test_agent_waits_for_an_approved_action(memory, embedder):
    llm = ScriptedLLM([call("send_report"), "Sent."])
    agent = make(memory, embedder, llm, tool_note_after=0.1, tool_give_up_after=0.3)
    try:
        assert agent.run("send the report") == "Sent."
    finally:
        agent.wait_background(5)
    assert tools_seen(llm, 1)[0] == "report sent"


def test_no_watchdog_without_settings(memory, embedder):
    llm = ScriptedLLM([call("fix_draft", '{"n": 1}'), "Fixed."])
    agent = make(memory, embedder, llm)
    seen = []
    real = threading.Thread.start

    def spy(self):
        seen.append(self.name)
        return real(self)
    threading.Thread.start = spy
    try:
        agent.run("fix draft 1")
    finally:
        threading.Thread.start = real
        agent.wait_background(5)
    assert not any(n.startswith("tool-") for n in seen)


def test_a_long_job_carries_on_past_the_step_limit(memory, embedder):
    FixDraft.fixed = []
    replies = [call("fix_draft", f'{{"n": {i}}}', id=f"c{i}") for i in range(1, 6)] + ["All 5 drafts fixed."]
    llm = ScriptedLLM(replies)
    agent = make(memory, embedder, llm, max_steps=2, long_job_rounds=3)
    said = []
    try:
        assert agent.run("fix drafts 1 to 5", progress=said.append) == "All 5 drafts fixed."
    finally:
        agent.wait_background(5)
    assert FixDraft.fixed == [1, 2, 3, 4, 5]
    assert any("Still on it" in s for s in said)
    notes = [m["content"] for m in llm.calls[-1]["messages"] if m["role"] == "user"]
    assert any("Carry on with what's LEFT" in n for n in notes)


def test_without_rounds_it_stops_at_the_limit(memory, embedder):
    FixDraft.fixed = []
    replies = [call("fix_draft", f'{{"n": {i}}}', id=f"c{i}") for i in range(1, 3)] + ["Did 2 of 5."]
    llm = ScriptedLLM(replies)
    agent = make(memory, embedder, llm, max_steps=2)
    try:
        assert agent.run("fix drafts 1 to 5") == "Did 2 of 5."
    finally:
        agent.wait_background(5)
    assert FixDraft.fixed == [1, 2]


def test_a_job_getting_nowhere_doesnt_get_more_rounds(memory, embedder):
    replies = [call("fix_draft", f'{{"n": {-i}}}', id=f"c{i}") for i in range(1, 3)] + ["Those drafts don't exist."]
    llm = ScriptedLLM(replies)
    agent = make(memory, embedder, llm, max_steps=2, long_job_rounds=3)
    try:
        assert agent.run("fix drafts -1 and -2") == "Those drafts don't exist."
    finally:
        agent.wait_background(5)
    assert len(llm.calls) == 3                          # two tool steps, then the forced answer: no extra round


def test_settings_reach_the_agent(memory, embedder):
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        a = yaml.safe_load(f)["agent"]
    assert (a["long_job_rounds"], a["tool_note_after"], a["tool_give_up_after"]) == (4, 120, 480)
    router = Router({"chat": [ScriptedLLM([])], "utility": [ScriptedLLM([])]})
    reg = SkillRegistry([], embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    assert (agent.long_job_rounds, agent.tool_note_after, agent.tool_give_up_after) == (4, 120, 480)
