"""Tony learns without being told twice: from mistakes his own check catches, from an attempt that failed before
another worked, from what the user's own phrases mean, and by turning a correction needed three times into a rule."""
import json

import pytest

from conftest import ScriptedLLM, call
from jarvis import dictionary, lessons, rules
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillError
from jarvis.skills.rules_skill import MyLessons, MyWords

ASK = "open notepad and then open the calculator"
UNDERSTOOD = json.dumps({"tools": ["open_app"], "steps": ["open notepad", "open the calculator"]})


def _agent(memory, embedder, chat, utility=(), smart=False):
    llm = ScriptedLLM(list(chat))
    util = ScriptedLLM(list(utility) + ['{"verdict": "done"}'] * 6)
    router = Router({"chat": [llm], "utility": [util]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    opened = []

    def open_app(**k):
        if k.get("app") == "word":
            raise SkillError("no app called 'word' is installed (did you mean 'winword'?)")
        opened.append(k.get("app"))
        return f"Opened {k.get('app')}."
    reg.skills["open_app"].run = open_app
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1, "smart_tools": smart,
                                         "obey_check": smart}}, router, reg, memory, lambda d: True, learn=False)
    return agent, llm, opened


def app(n, i="c"):
    return call("open_app", json.dumps({"app": n}), id=i + n)


# ---- 1. a mistake his own check caught -----------------------------------------------------------------------------

def test_a_mistake_his_own_check_caught_becomes_a_lesson(memory, embedder):
    agent, llm, opened = _agent(memory, embedder,
                                [app("notepad"), "Opened Notepad.", app("calculator", "d"), "Both are open.",
                                 app("notepad", "e"), app("calculator", "f"), "Both are open."],
                                [UNDERSTOOD, '{"verdict": "missing", "missing": ["open the calculator"]}',
                                 UNDERSTOOD, '{"verdict": "done"}'], smart=True)
    agent.run(ASK)
    [row] = lessons.load(memory)
    assert row["source"] == "self" and "left out: open the calculator" in row["correction"] and row["tools"] == ["open_app"]
    agent.run("please open notepad and the calculator")              # another day, worded differently
    system = llm.calls[4]["messages"][0]["content"]
    assert "LESSONS from requests like this one" in system and "You first left out: open the calculator" in system


def test_no_lesson_when_the_check_was_wrong_and_nothing_more_was_done(memory, embedder):
    agent, llm, _ = _agent(memory, embedder, [app("notepad"), "Opened Notepad.", "It is already open, as shown above."],
                           ['{"tools": ["open_app"], "steps": ["open notepad"]}',
                            '{"verdict": "missing", "missing": ["open notepad"]}'], smart=True)
    agent.run("open notepad on my laptop")
    assert lessons.load(memory) == []


# ---- 2. failed, then what worked ----------------------------------------------------------------------------------

def test_a_failed_attempt_then_what_worked_is_remembered(memory, embedder):
    agent, llm, opened = _agent(memory, embedder, [app("word"), app("winword", "d"), "Word is open.",
                                                   app("winword", "e"), "Word is open."])
    agent.run("open microsoft word for my essay")
    [row] = lessons.load(memory)
    assert row["source"] == "how" and "failed (no app called 'word'" in row["correction"]
    assert 'what worked: open_app({"app": "winword"})' in row["correction"]
    agent.run("open microsoft word for my essay again")
    assert "last time open_app" in llm.calls[3]["messages"][0]["content"]


def test_passing_troubles_teach_nothing(memory):
    calls = [("browse_web", '{"url": "x"}', "ERROR: the browser connection broke; reconnecting"),
             ("browse_web", '{"url": "x"}', "the page"),
             ("blog_publish", "{}", "ERROR: Blogger is asking to sign in"), ("blog_stats", "{}", "12 views")]
    assert lessons.from_failed_attempt(memory, "check my blog", calls) is None and lessons.load(memory) == []


def test_his_own_lessons_never_crowd_out_the_users_corrections(memory):
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Notepad", ["open_app"])
    for i in range(40):
        lessons.add(memory, f"do job number {i} alpha{i} beta{i}", f"tool{i} failed; what worked: other{i}", [], source="how")
    rows = lessons.load(memory)
    assert sum(r["source"] == "user" for r in rows) == 1 and sum(r["source"] == "how" for r in rows) == lessons.SELF_KEEP
    assert "from your corrections" in MyLessons(SkillContext(config={}, memory=memory)).run()


# ---- 3. the user's own words ---------------------------------------------------------------------------------------

def test_a_phrase_explained_in_a_correction_is_kept_and_used(memory, embedder):
    agent, llm, opened = _agent(memory, embedder, [app("wordpad"), "Opened WordPad.", app("notepad", "d"),
                                                   "Opened Notepad.", app("notepad", "e"), "Opened Notepad."])
    agent.run("open my writing app on the laptop")
    out = agent.run("That isn't what I wanted. My writing app is Notepad, not WordPad")
    assert "Noted: when you say “my writing app”, you mean Notepad." in out and "Noted for next time" not in out
    agent.run("put my shopping list in my writing app")              # a different request that uses the phrase
    assert "“my writing app” = Notepad" in llm.calls[4]["messages"][0]["content"]


def test_said_in_so_many_words_any_time(memory, embedder):
    agent, llm, _ = _agent(memory, embedder, ["Got it, Sir."])
    out = agent.run("When I say the shop I mean my Jumia store page")
    assert "when you say “the shop”, you mean my Jumia store page" in out
    assert dictionary.used_in(memory, "how is the shop doing today") == {"the shop": "my Jumia store page"}


@pytest.mark.parametrize("text", ["my mum is sick today", "the page is wrong", "No. The drafts page is what I want",
                                  "my laptop is very slow"])
def test_remarks_are_not_definitions(text):
    assert dictionary.extract(text, correcting=True) is None


def test_the_words_tool_and_the_built_in_meanings(memory):
    sk = MyWords(SkillContext(config={}, memory=memory))
    assert "Blogger's stats page" in sk.run(action="explain", phrase="what do you think the dashboard means")
    assert "“blogger tabs” = the sections of the Blogger dashboard" in sk.run()
    sk.run(action="add", phrase="The Dashboard", means="Tony's own window")
    assert dictionary.used_in(memory, "send me a screenshot of the dashboard") == {"the dashboard": "Tony's own window"}
    assert "Forgotten" in sk.run(action="forget", phrase="the dashboard")
    assert dictionary.used_in(memory, "send me a screenshot of the dashboard") == {}
    assert "no special meaning" in sk.run(action="explain", phrase="the vault")


# ---- 4. corrected three times -> offered as a standing rule ---------------------------------------------------------

def test_the_third_same_correction_offers_a_rule_and_yes_saves_it(memory, embedder):
    for _ in range(2):
        lessons.add(memory, "share the new post", "Share it on Facebook AND X, both", ["share_blog_post"])
    row = lessons.add(memory, "share the latest post please", "share it on Facebook and X, both", ["share_blog_post"])
    assert row["count"] == 3 and len(lessons.load(memory)) == 1
    offer = lessons.propose_rule(memory, row)
    assert "correct me about this 3 times" in offer and "make it a rule" in offer
    assert lessons.propose_rule(memory, lessons.load(memory)[0]) == ""           # offered once only
    agent, llm, _ = _agent(memory, embedder, ["Done: it's a standing rule now, Sir."])
    agent.run("make it a rule")
    [r] = rules.load(memory)
    assert r["text"].startswith("When I ask “share the latest post please”: share it on Facebook and X, both")
    assert "it is saved" in llm.calls[0]["messages"][0]["content"]


def test_an_offer_is_dropped_when_they_move_on(memory):
    row = None
    for _ in range(3):
        row = lessons.add(memory, "share the new post", "Share it on Facebook AND X, both", [])
    lessons.propose_rule(memory, row)
    assert lessons.accept_proposal(memory, "what's the weather in Accra") == ""
    assert lessons.accept_proposal(memory, "yes") == "" and rules.load(memory) == []
