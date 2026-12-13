"""'I'm not able to run any tools': when every online model is out, the small laptop model answers. Tony now says
so and why, instead of that model's false claim; long jobs don't carry on there; a tool that can't run in its own
thread runs the old way."""
import threading

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import Skill, SkillError


class Look(Skill):
    name = "look_up"
    description = "Look something up."
    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}}

    def run(self, n: int = 0) -> str:
        return f"found {n}"


class ThreadBound(Skill):
    """Like a Windows COM object: works only on the thread that made it."""
    name = "read_screen"
    description = "Read the screen."
    runs: list = []

    def __init__(self, ctx):
        super().__init__(ctx)
        self.home = threading.get_ident()

    def run(self) -> str:
        if threading.get_ident() != self.home:
            raise OSError(-2147417842, "The application called an interface that was marshalled for a different thread")
        self.runs.append(1)
        return "screen text"


class SaysThread(Skill):
    name = "post_thread"
    description = "Post in a forum thread."

    def run(self) -> str:
        raise SkillError("that forum thread is locked")


def make(memory, embedder, chain, **attrs):
    ctx = SkillContext(memory=memory)
    reg = SkillRegistry([Look(ctx), ThreadBound(ctx), SaysThread(ctx)], embedder)
    router = Router({"chat": chain, "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=20,
                  **({"max_steps": attrs.pop("max_steps")} if "max_steps" in attrs else {}))
    for k, v in attrs.items():
        setattr(agent, k, v)
    return agent


def local(replies):
    return ScriptedLLM(replies, label="ollama/qwen2.5:3b-instruct")


def run(agent, text, **kw):
    try:
        return agent.run(text, **kw)
    finally:
        agent.wait_background(5)


def test_the_laptop_models_refusal_is_replaced_with_the_real_reason(memory, embedder):
    cloud = ScriptedLLM([], label="groq/openai/gpt-oss-120b")
    agent = make(memory, embedder, [cloud, local(["I'm not able to run any tools right now."] * 3)])
    st = agent.router._st(cloud)
    st.cooldown_until, st.reason = agent.router.clock() + 600, "rate limited"
    out = run(agent, "check my blog stats")
    assert "not able to run any tools" not in out
    assert out.startswith("⚠️ My online AI models are all out right now")
    assert "Groq (gpt-oss-120b): free allowance used up for now, back in" in out
    assert "MISTRAL_API_KEY" in out                      # the user has no Mistral key: a second free one would help


def test_a_cloud_answer_is_left_alone(memory, embedder):
    agent = make(memory, embedder, [ScriptedLLM(["I can't do that, Sir."] * 3, label="groq/gpt-oss-120b")])
    out = run(agent, "tell me a joke about cats")
    assert "⚠️" not in out and "can't do that" in out


def test_offline_mode_chosen_by_the_user_isnt_flagged(memory, embedder):
    agent = make(memory, embedder, [local(["Hello Sir."])])
    agent.router.mode = "offline"
    assert run(agent, "hello") == "Hello Sir."


def test_the_laptop_model_doing_the_job_keeps_its_answer(memory, embedder):
    agent = make(memory, embedder, [local([call("look_up", '{"n": 3}'), "I found 3."])])
    assert run(agent, "look up 3") == "I found 3."           # it used a tool and didn't refuse: nothing to add


def test_no_extra_rounds_on_the_laptop_model(memory, embedder):
    replies = [call("look_up", f'{{"n": {i}}}', id=f"c{i}") for i in range(1, 4)] + ["Did 2."]
    llm = local(replies)
    agent = make(memory, embedder, [llm], max_steps=2, long_job_rounds=3)
    run(agent, "look up 1 to 5")
    assert len(llm.calls) == 3                               # 2 tool steps, then the forced answer: no round 2


def test_a_thread_bound_tool_runs_the_old_way(memory, embedder):
    Agent._thread_shy.discard("read_screen")
    ThreadBound.runs = []
    llm = ScriptedLLM([call("read_screen"), call("read_screen", id="c2"), "It says hi."])
    agent = make(memory, embedder, [llm], tool_note_after=60, tool_give_up_after=120)
    try:
        assert run(agent, "read my screen") == "It says hi."
        tools = [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"]
        assert tools == ["screen text"] and ThreadBound.runs == [1]
        assert "read_screen" in Agent._thread_shy
    finally:
        Agent._thread_shy.discard("read_screen")


def test_an_ordinary_error_mentioning_a_thread_isnt_retried(memory, embedder):
    llm = ScriptedLLM([call("post_thread"), "The forum thread is locked."])
    agent = make(memory, embedder, [llm], tool_note_after=60, tool_give_up_after=120)
    run(agent, "post in the thread")
    assert "post_thread" not in Agent._thread_shy
    assert [m["content"] for m in llm.calls[1]["messages"] if m["role"] == "tool"][0].startswith(
        "ERROR: that forum thread is locked")
