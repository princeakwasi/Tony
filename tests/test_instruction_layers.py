"""The instruction layers: standing rules always in view, an active task that follow-ups attach to, clicks that are
verified, and builders that get the user's own words."""
import io
import json
import time

import pytest

from conftest import ScriptedLLM, call
from jarvis import rules
from jarvis.agent import Agent
from jarvis.agent import task as tasks
from jarvis.integrations import pointer
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.dev import with_own_words
from jarvis.skills.rules_skill import MyRules


def _agent(memory, embedder, chat, utility=(), smart=True):
    llm, util = ScriptedLLM(list(chat)), ScriptedLLM(list(utility) + ['{"verdict": "done"}'] * 6)
    router = Router({"chat": [llm], "utility": [util]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    opened = []
    reg.skills["open_app"].run = lambda **k: opened.append(k.get("app")) or f"Opened {k.get('app')}."
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1, "smart_tools": smart,
                                         "obey_check": smart}}, router, reg, memory, lambda d: True, learn=False)
    return agent, llm, util, opened


def system_of(llm, i=0):
    return llm.calls[i]["messages"][0]["content"]


# ---- layer 1: standing rules -----------------------------------------------------------------------------------

def test_a_saved_rule_is_in_front_of_tony_on_an_unrelated_request(memory, embedder):
    rules.add(memory, "never close any window unless I ask")
    agent, llm, _, _ = _agent(memory, embedder, ["Why did the cat sit on the laptop? To keep an eye on the mouse, Sir."],
                              smart=False)
    agent.run("tell me a joke about cats")
    assert "STANDING RULES" in system_of(llm) and "never close any window unless I ask" in system_of(llm)


def test_a_rule_given_in_a_message_is_saved_in_the_users_words(memory, embedder):
    understood = json.dumps({"tools": [], "steps": [], "dont": [], "relates": "new",
                             "rule": "always share every post on Facebook and X"})
    agent, llm, _, _ = _agent(memory, embedder, ["I'll follow that from now on, Sir."], [understood])
    agent.run("From now on always share every post on Facebook and X after publishing")
    assert [r["text"] for r in rules.load(memory)] == ["always share every post on Facebook and X"]
    assert "it is saved" in system_of(llm)


@pytest.mark.parametrize("said,quoted", [("I never got the email from the bank", "never email the bank"),
                                         ("do you always share to X?", "always share to X"),
                                         ("open notepad", "always open notepad")])
def test_passing_remarks_are_not_saved_as_rules(memory, said, quoted):
    assert rules.capture(memory, said, quoted) == "" and rules.load(memory) == []


def test_old_memories_that_read_like_rules_are_shown_too(memory):
    memory.upsert_fact("The user wants publishing to always include sharing on Facebook and X")
    memory.upsert_fact("The user's sister lives in Kumasi")
    ls = rules.lines(memory)
    assert any("always include sharing" in t for t in ls) and not any("Kumasi" in t for t in ls)


def test_my_rules_skill_lists_and_removes(memory):
    ctx = SkillContext(config={}, memory=memory)
    assert "every request" in MyRules(ctx).run(action="add", rule="never publish without asking me")
    assert "never publish without asking me" in MyRules(ctx).run()
    assert "Removed" in MyRules(ctx).run(action="remove", which="1") and rules.load(memory) == []


# ---- layers 3 and 4: the active task --------------------------------------------------------------------------

def test_try_again_is_about_the_task_just_given(memory, embedder):
    agent, llm, _, opened = _agent(memory, embedder, [call("open_app", '{"app": "notepad"}'), "Opened Notepad.",
                                                      call("open_app", '{"app": "notepad"}', id="c2"), "Opened it again."],
                                   smart=False)
    agent.run("open notepad on my laptop please")
    agent.run("try again")
    s = system_of(llm, 2)
    assert "ACTIVE TASK" in s and "open notepad on my laptop please" in s and "continues this task" in s
    assert "open_app" in {t["function"]["name"] for t in llm.calls[2]["tools"]}     # the same tools come back
    assert tasks.load(memory)["said"] == ["try again"]


def test_a_correction_redoes_the_same_task(memory, embedder):
    agent, llm, _, _ = _agent(memory, embedder, [call("open_app", '{"app": "paint"}'), "Opened Paint.",
                                                 call("open_app", '{"app": "notepad"}', id="c2"), "Opened Notepad."],
                              smart=False)
    agent.run("open notepad on my laptop please")
    agent.run("That isn’t what I wanted")
    assert "done WRONG" in system_of(llm, 2) and "open notepad on my laptop please" in system_of(llm, 2)


def test_a_new_request_or_a_question_does_not_attach(memory, embedder):
    agent, llm, _, _ = _agent(memory, embedder, [call("open_app", '{"app": "notepad"}'), "Opened Notepad.",
                                                 "It's 3 o'clock."], smart=False)
    agent.run("open notepad on my laptop please")
    agent.run("what time is it now")
    assert "ACTIVE TASK" not in system_of(llm, 2)
    assert tasks.load(memory)["asked"] == "open notepad on my laptop please"       # a question doesn't replace the task


def test_relation_rules_and_age():
    old = {"asked": "x", "at": time.time() - 3 * 3600}
    assert tasks.relation("continue", old) == "continue"                 # explicit words reach back a day
    assert tasks.relation("make it bigger", old, "continue") == "new"    # a guess by meaning must be recent
    assert tasks.relation("make it bigger", {"asked": "x", "at": time.time()}, "continue") == "continue"
    assert tasks.relation("continue", None) == "new"


def test_the_check_sees_rules_and_the_whole_task(memory, embedder):
    rules.add(memory, "never close any window unless I ask")
    agent, llm, util, _ = _agent(memory, embedder, [call("open_app", '{"app": "notepad"}'), "Opened Notepad.",
                                                    call("open_app", '{"app": "notepad"}', id="c2"), "Done again."],
                                 ['{"tools": ["open_app"], "steps": ["open notepad"]}', '{"verdict": "done"}',
                                  '{"tools": [], "steps": []}', '{"verdict": "done"}'])
    agent.run("open notepad on my laptop please")
    agent.run("do it again")
    checks = [c["messages"][0]["content"] for c in util.calls if "check an assistant's work" in c["messages"][0]["content"]]
    assert len(checks) == 2 and "never close any window" in checks[0]
    assert "open notepad on my laptop please" in checks[1] and "Now they say: do it again" in checks[1]


# ---- verify: a click that changed nothing is not a success -----------------------------------------------------

def _png(color):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (320, 200), color).save(buf, "PNG")
    return buf.getvalue()


def test_screen_change_detection():
    assert pointer.changed(_png("white"), _png("white")) is False
    assert pointer.changed(_png("white"), _png("navy")) is True
    assert pointer.changed(b"", _png("white")) is None


def test_click_reports_when_nothing_changed():
    class SW:
        def supported(self): return True
        def list_windows(self): return [{"hwnd": 1, "title": "Blogger - Edge"}]
        def match_window(self, w, wins): return wins[0], []
        def is_tony(self, w): return False
        def bring_to_front(self, w): pass
        def capture(self, w): return _png("white")
        def _rect(self, h): return (0, 0, 320, 200)
        def describe(self, w): return "the Edge window"
    clicks = []
    control = type("C", (), {"click": lambda self, x, y, button="left", double=False: clicks.append((x, y))})()
    got = pointer.click_on(None, "the Stats link", "edge", ask=lambda q, png: '{"found": true, "x": 0.5, "y": 0.5, '
                           '"label": "Stats"}', sw=SW(), control=control, sleep=lambda s: None)
    assert clicks and got["changed"] is False


# ---- whoever builds gets the user's own words -----------------------------------------------------------------

def test_builders_get_what_the_user_actually_said():
    ctx = SkillContext(config={})
    ctx.task_text = "build me a tracker for my blog posts with a green header and a table of views per day"
    out = with_own_words(ctx, "A blog post tracker.")
    assert "own words (authoritative" in out and "green header" in out
    assert with_own_words(ctx, out) == out                               # not added twice
    ctx.task_text = "yes go ahead"
    assert with_own_words(ctx, "A blog post tracker.") == "A blog post tracker."
