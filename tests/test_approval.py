import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.approval import FLOOR, ApprovalPolicy
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry


class Fake:
    def __init__(self, risky):
        self._risky = risky

    def is_risky(self, args):
        return self._risky


SAFE, RISKY = Fake(False), Fake(True)


def test_actions_mode_matches_old_behavior():
    p = ApprovalPolicy("actions")
    assert p.needs("calculator", SAFE, {}) is False
    assert p.needs("write_file", RISKY, {}) is True


def test_all_mode_asks_for_everything():
    p = ApprovalPolicy("all")
    assert p.needs("calculator", SAFE, {}) is True
    assert p.needs("web_search", SAFE, {}) is True


def test_none_mode_asks_for_nothing_except_floor():
    p = ApprovalPolicy("none")
    assert p.needs("calculator", SAFE, {}) is False
    assert p.needs("run_shell", SAFE, {}) is True       # floor still asks


def test_floor_tools_always_ask_even_in_all_or_none():
    for mode in ("all", "actions", "none"):
        p = ApprovalPolicy(mode)
        for tool in FLOOR:
            assert p.needs(tool, SAFE, {}) is True, (mode, tool)


def test_allow_list_skips_prompt_including_floor_when_explicit():
    p = ApprovalPolicy("all", allow=["calculator", "run_shell"])
    assert p.needs("calculator", SAFE, {}) is False
    assert p.needs("run_shell", SAFE, {}) is False      # explicit opt-in overrides the floor
    assert p.needs("web_search", SAFE, {}) is True


def test_always_ask_forces_prompt_in_actions_mode():
    p = ApprovalPolicy("actions", always_ask=["web_search"])
    assert p.needs("web_search", SAFE, {}) is True


def test_from_config_and_fallback():
    p = ApprovalPolicy.from_config({"approval": {"mode": "all", "allow": ["calculator"]}})
    assert p.mode == "all" and "calculator" in p.allow
    assert ApprovalPolicy.from_config({}).mode == "actions"
    assert ApprovalPolicy.from_config({"approval": {"mode": "bogus"}}).mode == "actions"


def test_agent_honours_all_mode_asks_before_read_only(memory, embedder):
    llm = ScriptedLLM([call("calculator", '{"expression": "2+2"}'), "4"])
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    asked = []
    agent = Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]}), reg, memory,
                  confirm=lambda d: asked.append(d) or True, top_k_skills=40, learn=False)
    agent.approval = ApprovalPolicy("all")
    agent.run("what is 2 plus 2")
    assert asked and "calculator" in asked[0]          # even the calculator was confirmed


def test_agent_default_is_actions_mode(memory, embedder):
    llm = ScriptedLLM([call("calculator", '{"expression": "2+2"}'), "4"])
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    asked = []
    agent = Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]}), reg, memory,
                  confirm=lambda d: asked.append(d) or True, top_k_skills=40, learn=False)
    agent.run("what is 2 plus 2")
    assert asked == []                                 # read-only skill not confirmed by default
