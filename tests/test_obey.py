"""Tony does what he was told: the instruction is restated as steps in the user's own words, and before he replies an
independent check compares what he did with what was asked; a missed part or 'something else' is sent back once."""
import json

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.picker import brief, check, own_words
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry

ASK = "open notepad and then open the calculator"
UNDERSTOOD = json.dumps({"tools": ["open_app"], "steps": ["open notepad", "open the calculator", "email my boss"],
                         "dont": []})


def _agent(memory, embedder, chat, utility, obey=True):
    llm, util = ScriptedLLM(chat), ScriptedLLM(utility + ['{"facts": []}'] * 5)
    router = Router({"chat": [llm], "utility": [util]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    opened = []
    reg.skills["open_app"].run = lambda **k: opened.append(k.get("name") or k.get("app") or str(k)) or f"Opened {k}."
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1, "smart_tools": True, "obey_check": obey}},
                              router, reg, memory, lambda d: True, learn=False)
    return agent, llm, util, opened


def _arg(reg_name="notepad"):
    return json.dumps({"app": reg_name})


def test_steps_in_the_users_own_words_reach_the_model_and_invented_ones_dont(memory, embedder):
    agent, llm, util, _ = _agent(memory, embedder, [call("open_app", _arg()), "Opened Notepad."],
                                 [UNDERSTOOD, '{"verdict": "done", "missing": [], "extra": []}'])
    agent.run(ASK)
    system = llm.calls[0]["messages"][0]["content"]
    assert "1. open notepad" in system and "2. open the calculator" in system
    assert "email my boss" not in system                       # not in what the user wrote: dropped


def test_a_missed_part_is_sent_back_and_done(memory, embedder):
    agent, llm, util, opened = _agent(
        memory, embedder,
        [call("open_app", _arg("notepad")), "I opened Notepad, Sir.",
         call("open_app", _arg("calculator"), id="c2"), "Notepad and the Calculator are both open, Sir."],
        [UNDERSTOOD, '{"verdict": "missing", "missing": ["open the calculator"], "extra": []}'])
    out = agent.run(ASK)
    assert len(opened) == 2 and "both open" in out
    note = llm.calls[2]["messages"][-1]["content"]
    assert "Not done yet: open the calculator" in note and "Don't repeat anything that already succeeded" in note
    assert "open_app" in util.calls[1]["messages"][0]["content"]            # the checker saw what was really done


def test_checked_only_once(memory, embedder):
    agent, llm, util, opened = _agent(
        memory, embedder, [call("open_app", _arg()), "Opened Notepad.", "The calculator can't be opened: it failed."],
        [UNDERSTOOD, '{"verdict": "different", "missing": [], "extra": []}',
         '{"verdict": "different", "missing": [], "extra": []}'])
    assert "failed" in agent.run(ASK)
    assert sum("check an assistant's work" in c["messages"][0]["content"] for c in util.calls) == 1


def test_a_broken_checker_changes_nothing(memory, embedder):
    for bad in ["not json at all", '{"verdict": "maybe"}', RuntimeError("down")]:
        agent, llm, util, opened = _agent(memory, embedder, [call("open_app", _arg()), "Opened Notepad."],
                                          [UNDERSTOOD, bad])
        assert agent.run(ASK) == "Opened Notepad." and len(opened) == 1


def test_off_means_no_check(memory, embedder):
    agent, llm, util, _ = _agent(memory, embedder, [call("open_app", _arg()), "Opened Notepad."], [UNDERSTOOD], obey=False)
    agent.run(ASK)
    assert not any("check an assistant's work" in c["messages"][0]["content"] for c in util.calls)


def test_own_words_and_brief():
    said = "open my Blogger posts, click Drafts and send me a screenshot. Don't close anything"
    assert own_words(["open my Blogger posts", "click Drafts", "delete the old drafts and tidy up"], said) == [
        "open my Blogger posts", "click Drafts"]
    b = brief(["click Drafts"], ["close anything"])
    assert "1. click Drafts" in b and "NOT to: close anything" in b and brief([], []) == ""


def test_check_without_models_says_done():
    assert check(Router({"chat": [ScriptedLLM([])]}), "x", [], [], "y")["verdict"] == "done"
