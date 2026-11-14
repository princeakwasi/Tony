"""A fast model reads the whole tool list and ADDS the tools a request needs that word matching missed."""
from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.picker import catalogue, parse_picks, pick, worth_picking
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry


def _setup(memory, embedder, chat_replies, picker_reply, smart=True):
    llm = ScriptedLLM(chat_replies)
    util = ScriptedLLM([picker_reply] + ['{"facts": []}'] * 5)
    router = Router({"chat": [llm], "utility": [util]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["blog_files"].run = lambda **k: "I checked 3 file(s): 3 already published."
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1, "smart_tools": smart}},
                              router, reg, memory, lambda d: True, learn=False)
    return agent, llm, util, reg


def offered(llm_call):
    return {t["function"]["name"] for t in (llm_call["tools"] or [])}


def test_picked_tool_is_offered_and_used(memory, embedder):
    agent, llm, util, _ = _setup(memory, embedder,
                                 [call("blog_files", '{}'), "All 3 files are already published, Sir."],
                                 '{"tools": ["blog_files"]}')
    out = agent.run("check whether the posts sitting in my folder went up")
    assert "blog_files" in offered(llm.calls[0])
    assert "published" in out
    assert "TOOLS:" in util.calls[0]["messages"][0]["content"] and util.calls[0]["json_mode"]


def test_off_means_no_extra_call(memory, embedder):
    agent, llm, util, _ = _setup(memory, embedder, ["Hello Sir."], '{"tools": ["blog_files"]}', smart=False)
    agent.run("check whether the posts sitting in my folder went up")
    assert "blog_files" not in offered(llm.calls[0])
    assert not any("TOOLS:" in c["messages"][0]["content"] for c in util.calls)


def test_picker_failure_changes_nothing(memory, embedder):
    agent, llm, util, _ = _setup(memory, embedder, ["Okay Sir."], RuntimeError("down"))
    assert agent.run("check whether the posts sitting in my folder went up") == "Okay Sir."


def test_small_talk_skips_picker():
    assert not worth_picking("thanks")
    assert not worth_picking("hello Tony")
    assert worth_picking("send me a screenshot of the dashboard")


def test_parse_picks_keeps_real_tools_only():
    known = {"send_screenshot", "browse_web"}
    assert parse_picks('```json\n{"tools": ["send_screenshot", "made_up"]}\n```', known) == ["send_screenshot"]
    assert parse_picks("I'd use send_screenshot then browse_web", known) == ["send_screenshot", "browse_web"]
    assert parse_picks("nonsense", known) == []


def test_catalogue_lists_every_tool(memory, embedder):
    router = Router({"chat": [ScriptedLLM([])]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    cat = catalogue(reg)
    assert all(f"{n}:" in cat for n in reg.skills)
    assert pick(router, reg, "send me a screenshot") == []          # no utility models: silently nothing
