import json

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.parsing import StreamGate, parse_arguments, parse_text_tool_calls
from jarvis.llm.router import AllProvidersFailed, Router
from jarvis.skills import SkillContext, SkillRegistry


_agents = []


@pytest.fixture(autouse=True)
def _drain_background():
    yield
    for a in _agents:  # finish background learning before the memory fixture closes the DB
        a.wait_background(5)
    _agents.clear()


def make_agent(memory, embedder, chat, utility=None, confirm=lambda d: True, **kw):
    router = Router({"chat": [chat], "utility": [utility or ScriptedLLM(['{"facts": []}'] * 10)]})
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    agent = Agent(router, reg, memory, confirm, top_k_skills=20, **kw)
    _agents.append(agent)
    return agent


def tool_msgs(llm, i=-1):
    return [m for m in llm.calls[i]["messages"] if m["role"] == "tool"]


def test_tool_then_answer(memory, embedder):
    llm = ScriptedLLM([call("calculator", '{"expression": "6*7"}'), "It's 42."])
    agent = make_agent(memory, embedder, llm)
    out = []
    assert agent.run("what is 6 times 7", stream=out.append) == "It's 42."
    assert "6*7 = 42" in tool_msgs(llm)[0]["content"]
    assert "".join(out) == "It's 42."


def test_invalid_args_are_reported_back_for_repair(memory, embedder):
    llm = ScriptedLLM([call("calculator", '{"expr": "1+1"}'), call("calculator", '{"expression": "1+1"}', id="c2"), "2"])
    make_agent(memory, embedder, llm).run("1+1?")
    assert "invalid arguments" in tool_msgs(llm, 1)[0]["content"]
    assert "= 2" in tool_msgs(llm, 2)[1]["content"]


def test_text_encoded_tool_call_is_recovered_and_not_streamed(memory, embedder):
    llm = ScriptedLLM(['{"name": "calculator", "arguments": {"expression": "2+2"}}', "Four."])
    out = []
    assert make_agent(memory, embedder, llm).run("2+2", stream=out.append) == "Four."
    assert "".join(out) == "Four."
    assert "2+2 = 4" in tool_msgs(llm)[0]["content"]


def test_risky_tool_denied(memory, embedder):
    llm = ScriptedLLM([call("run_shell", '{"command": "rm -rf ~/Downloads/old"}'), "Okay, I won't."])
    asked = []
    agent = make_agent(memory, embedder, llm, confirm=lambda d: asked.append(d) or False)
    agent.run("delete my old downloads")
    assert asked == ["run in Command Prompt:  rm -rf ~/Downloads/old"]
    assert "declined" in tool_msgs(llm)[0]["content"]


def test_duplicate_call_blocked(memory, embedder):
    c = '{"expression": "1+1"}'
    llm = ScriptedLLM([call("calculator", c), call("calculator", c, id="c2"), "2"])
    make_agent(memory, embedder, llm).run("1+1")
    assert "already made this exact call" in tool_msgs(llm, 2)[1]["content"]


def test_step_limit_forces_final_answer(memory, embedder):
    llm = ScriptedLLM([call("calculator", json.dumps({"expression": f"{i}+1"}), id=f"c{i}") for i in range(2)] + ["done"])
    assert make_agent(memory, embedder, llm, max_steps=2).run("loop") == "done"
    assert llm.calls[-1]["tools"] is None


def test_learns_facts_and_uses_them_next_session(memory, embedder):
    utility = ScriptedLLM(['{"facts": ["User prefers Python for scripting."]}', '{"facts": []}'])
    llm = ScriptedLLM(["Noted.", "Use Python."])
    agent = make_agent(memory, embedder, llm, utility=utility)
    agent.run("I always prefer Python for scripting")
    agent.wait_background(5)
    agent.reset()
    agent.run("which language for my scripting task?")
    assert "User prefers Python for scripting." in llm.calls[-1]["messages"][0]["content"]


def test_history_compaction_summarises(memory, embedder):
    utility = ScriptedLLM(["S1: talked about farms", "S2: farms and goats"])
    llm = ScriptedLLM(["x" * 300] * 3)
    agent = make_agent(memory, embedder, llm, utility=utility, history_char_budget=500, learn=False)
    for i in range(3):
        agent.run(f"message {i}")
    # compaction ran after turns 2 and 3; the second summary builds on the first
    assert agent.summary == "S2: farms and goats"
    assert "S1: talked about farms" in utility.calls[1]["messages"][0]["content"]
    assert "S1: talked about farms" in llm.calls[-1]["messages"][0]["content"]  # summary injected into prompt
    assert len(agent.history) == 2


def test_router_falls_back():
    bad = ScriptedLLM([ConnectionError("down")], label="groq/big")
    good = ScriptedLLM(["hi"], label="ollama/small")
    r = Router({"chat": [bad, good]})
    assert r.chat("chat", []).content == "hi" and r.last_used["chat"] == "ollama/small"
    with pytest.raises(AllProvidersFailed):
        Router({"chat": [ScriptedLLM([ConnectionError("x")])]}).chat("chat", [])


def test_parse_helpers():
    known = {"web_search"}
    assert parse_text_tool_calls('<tool_call>{"name":"web_search","arguments":{"query":"q"}}</tool_call>', known)[0].name == "web_search"
    assert parse_text_tool_calls('```json\n{"function":{"name":"web_search","arguments":"{\\"query\\":\\"q\\"}"}}\n```', known)
    assert parse_text_tool_calls('{"name":"rm_rf","arguments":{}}', known) == []
    assert parse_text_tool_calls("plain answer", known) == []
    assert parse_arguments("") == ({}, None)
    assert parse_arguments('{"a":1}}')[0] == {"a": 1}
    assert parse_arguments("nope")[1]


def test_stream_gate():
    out = []
    g = StreamGate(out.append)
    for ch in ["Hel", "lo"]:
        g(ch)
    assert "".join(out) == "Hello" and g.emitted
    out2 = []
    g2 = StreamGate(out2.append)
    g2('{"name": "x"}')
    assert out2 == [] and not g2.emitted


def test_timing_event_reports_where_the_time_went(memory, embedder):
    llm = ScriptedLLM([call("calculator", '{"expression": "6*7"}'), "It's 42."])
    agent = make_agent(memory, embedder, llm)
    events = []
    agent.on_event = lambda kind, d: events.append((kind, d))
    agent.run("what is 6 times 7")
    timing = [d for k, d in events if k == "timing"]
    assert len(timing) == 1
    t = timing[0]
    assert t["llm_calls"] == 2 and t["tool_names"] == ["calculator"]
    assert t["total"] >= t["llm"] >= 0 and t["tools"] >= 0 and t["prep"] >= 0


def test_offline_mode_uses_lean_settings(memory, embedder):
    llm = ScriptedLLM(["ok"] * 4)
    agent = make_agent(memory, embedder, llm)
    agent.offline_overrides = {"top_k_skills": 1, "history_char_budget": 40, "learn": False}
    agent.history = [{"role": "user", "content": "x" * 30}, {"role": "assistant", "content": "y" * 30},
                     {"role": "user", "content": "short"}, {"role": "assistant", "content": "reply"}]
    agent.router.mode = "offline"
    agent.run("hello there")
    sent = llm.calls[-1]["messages"]
    # system + trimmed history (only the last short pair fits) + the new user message
    assert [m["content"] for m in sent[1:]] == ["short", "reply", "hello there"]
    assert agent._bg == []  # no background learning offline
    n_offline = len(llm.calls[-1]["tools"] or [])

    agent.router.mode = "online"
    agent.run("hello there")
    assert len(llm.calls[-1]["tools"] or []) > n_offline
    assert len(llm.calls[-1]["messages"]) > len(sent)


def test_history_tail_starts_at_a_user_turn(memory, embedder):
    agent = make_agent(memory, embedder, ScriptedLLM(["ok"]))
    agent.history = [{"role": "assistant", "content": "Good morning!"},
                     {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    assert agent._history_tail(1000)[0]["role"] == "user"
    assert agent._history_tail(0) == []


def test_activity_log_records_offered_used_errors_and_denials(memory, embedder, tmp_path, monkeypatch, capsys):
    import logging
    from jarvis import logfile
    for lg in (logging.getLogger(), logging.getLogger(logfile.ACTIVITY)):  # fresh handler for this test's file
        for h in [h for h in lg.handlers if getattr(h, "_tony", False)]:
            lg.removeHandler(h)
    monkeypatch.setenv("JARVIS_LOG_FILE", str(tmp_path / "tony.log"))
    logfile.setup_file_logging()
    llm = ScriptedLLM([call("calculator", '{"expr": "1"}'), call("delete_file", '{"path": "x.txt"}', id="c2"), "done"])
    agent = make_agent(memory, embedder, llm, confirm=lambda d: False)
    agent.run("compute and delete")
    for h in logging.getLogger(logfile.ACTIVITY).handlers:
        h.flush()
    text = logfile.tail()
    assert "tool calculator: invalid arguments" in text
    assert "tool delete_file: declined by the user" in text
    assert "turn: model" in text and "offered" in text and "compute and delete" not in text  # no message text
    from jarvis.cli import main
    assert main(["logs", "5"]) == 0 and "turn: model" in capsys.readouterr().out
