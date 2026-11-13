"""Tony was slow partly because every AI call carried ~9,000 tokens; now the fixed instructions are small, topic rules
come only when relevant, and 'why are you so slow?' is answered from his own measurements."""
import re

from conftest import ScriptedLLM, call
from jarvis import speed
from jarvis.agent.prompts import SYSTEM_PROMPT, address_line, topic_rules


def test_the_fixed_instructions_are_small():
    text = SYSTEM_PROMPT.format(name="Tony", now="now", address=address_line("Sir"), memory_block="", schedule_block="")
    assert len(text) // 4 < 1200                       # was ~4,200 tokens on every call


def test_topic_rules_come_only_with_their_tools():
    assert topic_rules({"calculator", "remember"}) == ""
    blog = topic_rules({"blog_publish"})
    assert "ALWAYS includes sharing on their Facebook and X" in blog and "browser_click" not in blog
    assert "NUMBERED list" in topic_rules({"browse_web"})
    assert "STRUCTURED" in topic_rules(set(), "what are my shifts this week")


def test_every_turn_is_timed_and_saved(memory, embedder):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillContext, SkillRegistry
    llm = ScriptedLLM([call("calculator", '{"expression": "2+2"}'), "4"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    agent.run("what is 2+2")
    rows = speed.recent(memory)
    assert rows and rows[-1]["llm_calls"] == 2 and "waited" in rows[-1] and rows[-1]["prompt_tokens"] > 0
    system = llm.calls[0]["messages"][0]["content"]
    assert "Blog: publishing ALWAYS" not in system                 # blog rules don't ride along on a sum


def test_the_report_names_the_real_reasons():
    rows = [{"total": 40, "llm": 35, "tools": 2, "llm_calls": 3, "waited": 30, "failovers": 2, "model": "groq/openai/gpt-oss-120b",
             "tool_names": ["web_search"], "at": "10:00"},
            {"total": 95, "llm": 90, "tools": 1, "llm_calls": 2, "waited": 0, "failovers": 3,
             "model": "ollama/qwen2.5:3b-instruct", "tool_names": [], "at": "10:05"},
            {"total": 8, "llm": 6, "tools": 1, "llm_calls": 1, "waited": 0, "failovers": 0,
             "model": "groq/openai/gpt-oss-120b", "tool_names": [], "at": "10:07"}]
    out = speed.report(rows)
    assert "My last 3 replies took 40 seconds each in the middle" in out
    assert "waiting for busy free models" in out and "Mistral and NVIDIA" in out
    assert "small offline model" in out and "Slowest (95s at 10:05)" in out


def test_no_timings_yet():
    assert "haven't timed any replies yet" in speed.report([])


def test_why_so_slow_is_answered_directly():
    from jarvis.skills.system import SpeedReport
    for q in ("Why is Tony very slow in answering questions", "why are you so slow", "you're too slow", "speed check"):
        assert re.search(SpeedReport.direct, q, re.I), q
    assert not re.search(SpeedReport.direct, "slow down the music", re.I)
