"""The quick lane (taken from the user's Jarvis, which answers fast): a short plain question gets ONE model call, with
no tool-picker call before it and no instruction check after it. Instructions keep both."""
import json

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.quick import is_quick
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry

PICKER = "You prepare a request for an assistant called Tony"
CHECKER = "check an assistant's work"
UNDERSTOOD = json.dumps({"tools": ["open_app"], "steps": ["open notepad", "open the calculator"], "dont": []})


@pytest.mark.parametrize("text", [
    "is my firewall on?", "what's the time in London?", "who is the president of Ghana", "how many views today?",
    "What is 12 times 7?", "hi", "thanks Tony", "explain how solar panels work", "tell me a joke",
    "do I have any meetings tomorrow?"])
def test_plain_questions_take_the_quick_lane(text):
    assert is_quick(text)


@pytest.mark.parametrize("text", [
    "Click on Stats and send me a screenshot",                 # an instruction
    "can you send me a screenshot of my blog stats?",          # an instruction phrased as a question
    "open notepad and then open the calculator",
    "from now on always share my posts to X",                  # a standing rule
    "what's the weather and also remind me at 5 to call mum?",  # several things at once
    "what is on www.example.com?",                             # a web address: may need the browser
    "Check my email for anything from the bank",
    "write a blog post about cocoa prices",
    "the stats page",                                          # not a question
    "what " + "very " * 30 + "long question is this?",        # long
    ""])
def test_instructions_rules_and_long_messages_take_the_full_path(text):
    assert not is_quick(text)


def _agent(memory, embedder, chat, utility, quick=True):
    llm, util = ScriptedLLM(chat), ScriptedLLM(utility + ['{"facts": []}'] * 5)
    router = Router({"chat": [llm], "utility": [util]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    opened = []
    reg.skills["open_app"].run = lambda **k: opened.append(str(k)) or f"Opened {k}."
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 3, "smart_tools": True, "obey_check": True,
                                         "quick_lane": quick}}, router, reg, memory, lambda d: True, learn=False)
    return agent, llm, util, opened


def asked(util, marker):
    return sum(marker in (c["messages"][0]["content"] or "") for c in util.calls)


def test_a_quick_question_is_one_model_call(memory, embedder):
    agent, llm, util, _ = _agent(memory, embedder,
                                 [call("calculator", json.dumps({"expression": "12*7"})), "12 times 7 is 84, Sir."],
                                 [UNDERSTOOD, '{"verdict": "done", "missing": [], "extra": []}'])
    assert agent.run("What is 12 times 7?") == "12 times 7 is 84, Sir."
    assert asked(util, PICKER) == 0 and asked(util, CHECKER) == 0       # nothing waited on before or after
    assert agent.timings[-1]["quick"] is True


def test_an_instruction_still_gets_the_picker_and_the_check(memory, embedder):
    agent, llm, util, opened = _agent(memory, embedder,
                                      [call("open_app", json.dumps({"app": "notepad"})), "Opened Notepad, Sir."],
                                      [UNDERSTOOD, '{"verdict": "done", "missing": [], "extra": []}'])
    agent.run("open notepad and then open the calculator")
    assert asked(util, PICKER) == 1 and asked(util, CHECKER) == 1 and agent.timings[-1]["quick"] is False


def test_switched_off_a_question_goes_the_full_path_as_before(memory, embedder):
    agent, llm, util, _ = _agent(memory, embedder,
                                 [call("calculator", json.dumps({"expression": "12*7"})), "84, Sir."],
                                 [json.dumps({"tools": ["calculator"], "steps": ["work out 12 times 7"], "dont": []}),
                                  '{"verdict": "done", "missing": [], "extra": []}'], quick=False)
    agent.run("What is 12 times 7?")
    assert asked(util, PICKER) == 1 and asked(util, CHECKER) == 1


def test_a_quick_question_that_gets_i_cant_is_still_retried_with_more_tools(memory, embedder):
    # the safety net the picker gave is kept: "I can't" with no tool used offers many more tools, once
    agent, llm, util, _ = _agent(memory, embedder,
                                 ["Sorry Sir, I can't work that out.",
                                  call("calculator", json.dumps({"expression": "12*7"})), "It's 84, Sir."], [])
    assert agent.run("What is 12 times 7?") == "It's 84, Sir."
    assert len(llm.calls) == 3 and asked(util, PICKER) == 0


def test_a_follow_up_to_the_current_task_is_not_quick(memory, embedder):
    import time
    from jarvis.agent import task as tasks
    assert is_quick("again?")                                   # looks like a question on its own...
    agent, llm, util, _ = _agent(memory, embedder, ["Done, Sir."] * 3,
                                 [UNDERSTOOD, '{"verdict": "done", "missing": [], "extra": []}'])
    tasks.save(memory, {"asked": "open notepad and then open the calculator", "steps": ["open notepad"],
                        "tools": ["open_app"], "at": time.time(), "reply": ""})
    agent.run("again?")
    assert agent.timings[-1]["quick"] is False                  # ...but it's about the task just given: full path
    agent.run("did it work?")
    assert agent.timings[-1]["quick"] is False


def test_a_fresh_question_during_a_task_is_still_quick():
    assert is_quick("what's the time in London?", task_in_progress=True)
    assert not is_quick("is it done yet?", task_in_progress=True) and is_quick("is it raining in Accra?")
