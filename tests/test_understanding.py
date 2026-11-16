"""5. one short question when a request has two different readings; 6. the weekly 'what I learned';
7. facts about himself from his real tools and parts; 8. remembered facts that go out of date."""
import datetime as dt
import json
import time
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis import channels, dictionary, lessons, review, rules
from jarvis import selfknowledge as sk
from jarvis.agent import Agent
from jarvis.agent.picker import clear_question
from jarvis.agent.prompts import memory_block
from jarvis.llm.router import Router
from jarvis.memory import freshness
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.rules_skill import AboutMe, LearningReview

UNCLEAR = {"tools": ["open_app"], "steps": ["open the report"],
           "unclear": {"question": "Which report do you mean", "options": ["the Blogger stats report", "the school report"]}}


class Chat:
    """A conversation that answers a clarifying question with `answer` (None = nobody answers)."""
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def confirm(self, d):
        return True

    def ask(self, q, o):
        return self.answer

    def ask_timed(self, q, o, seconds):
        self.asked.append((q, o, seconds))
        return self.answer


def _agent(memory, embedder, chat, utility, ask=True):
    llm = ScriptedLLM(list(chat))
    router = Router({"chat": [llm], "utility": [ScriptedLLM(list(utility) + ['{"verdict": "done"}'] * 6)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["open_app"].run = lambda **k: f"Opened {k.get('app')}."
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1, "smart_tools": True,
                                         "ask_when_unsure": ask}}, router, reg, memory, lambda d: True, learn=False)
    return agent, llm


@pytest.fixture
def chat():
    made = []

    def use(answer):
        c = Chat(answer)
        channels.use(c)
        made.append(c)
        return c
    yield use
    channels.use(None)


# ---- 5. ask when unsure ---------------------------------------------------------------------------------------------

def test_one_question_then_the_work_with_the_users_meaning_and_not_asked_twice(memory, embedder, chat):
    c = chat("the school report")
    agent, llm = _agent(memory, embedder, [call("open_app", '{"app": "school report"}'), "Opened your school report.",
                                           call("open_app", '{"app": "school report"}', id="c2"), "Opened it."],
                        [json.dumps(UNCLEAR), json.dumps(UNCLEAR)])
    out = agent.run("open the report for me now")
    assert c.asked == [("Which report do you mean?", ["the Blogger stats report", "the school report"], 180)]
    assert "They answered: “the school report”" in llm.calls[0]["messages"][0]["content"]
    assert "I'll take it to mean “the school report” without asking" in out
    memory.kv_set("clarify:last", "0")
    agent.run("open the report for me now")                           # the same request later: a lesson, no question
    assert len(c.asked) == 1 and "By this I mean: the school report" in llm.calls[2]["messages"][0]["content"]


def test_no_answer_means_the_likeliest_reading_said_openly(memory, embedder, chat):
    chat(None)
    agent, llm = _agent(memory, embedder, [call("open_app", '{"app": "stats"}'), "I took it as the stats report."],
                        [json.dumps(UNCLEAR)])
    agent.run("open the report for me now")
    system = llm.calls[0]["messages"][0]["content"]
    assert "didn't answer in 3 minutes" in system and "“the Blogger stats report”" in system and "you assumed" in system
    assert lessons.load(memory) == []                                 # a guess is never saved as what they mean


def test_no_question_when_off_when_nobody_is_there_or_twice_in_a_row(memory, embedder, chat):
    agent, llm = _agent(memory, embedder, ["ok", "ok", "ok"], [json.dumps(UNCLEAR)] * 3, ask=False)
    c = chat("x")
    agent.run("open the report for me now")
    assert c.asked == []                                              # switched off
    agent.ask_when_unsure = True
    channels.use(None)
    agent.run("open the report for me now")                           # nobody to ask: just carries on
    c = chat("the school report")
    memory.kv_set("clarify:last", str(time.time()))
    agent.run("open the report for me now")
    assert c.asked == []                                              # asked a moment ago: not again


def test_only_a_real_two_way_question_counts():
    assert clear_question({"question": "Which one", "options": ["A", "B"]}) == {"question": "Which one?", "options": ["A", "B"]}
    assert clear_question({"question": "Shall I?", "options": ["yes"]}) == {}
    assert clear_question({"question": "", "options": ["A", "B"]}) == {} and clear_question("x") == {}
    assert clear_question({"question": "Which", "options": ["A", "a", "B", "C", "D"]}) == {}


# ---- 8. facts that go out of date -----------------------------------------------------------------------------------

def ago(days):
    return (dt.datetime.now().astimezone() - dt.timedelta(days=days)).isoformat()


def test_old_changeable_facts_are_marked_lasting_ones_never():
    facts = [{"text": "The user's AdSense application is under review", "updated": ago(20)},
             {"text": "The user's sister lives in Kumasi", "updated": ago(400)},
             {"text": "The user works Tuesday and Friday this week", "updated": ago(5)},
             {"text": "The laptop costs GH₵ 6,500", "updated": ago(2)}]
    block = memory_block(facts, "")
    assert "under review [noted 20 days ago: this may have changed" in block
    assert "this week [noted 5 days ago" in block
    assert "Kumasi\n" in block + "\n" and "6,500 [" not in block      # lasting / still fresh: untouched


def test_the_date_reaches_the_prompt_from_memory(memory):
    memory.upsert_fact("The user's AdSense application is under review")
    got = memory.relevant_facts("is my adsense application approved", k=3)
    assert got and got[0]["updated"] and freshness.age_days(got[0]["updated"]) < 1


# ---- 6. the weekly review -------------------------------------------------------------------------------------------

def test_the_review_lists_what_is_new_with_how_to_remove_it(memory):
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Notepad", ["open_app"])
    lessons.from_own_check(memory, "open notepad and the calculator", ["open the calculator"], ["open_app"])
    dictionary.add(memory, "the shop", "my Jumia store page")
    rules.add(memory, "never close any window unless I ask")
    from jarvis.diagnostics import record_error
    for _ in range(3):
        record_error(memory, "share_blog_post", {}, "ERROR: X didn't confirm the post", "share it")
    text = review.build(memory)
    for part in ("From your corrections:", "my writing app is Notepad", "Your words:", "“the shop” = my Jumia store page",
                 "New standing rules:", "From my own mistakes", "left out: open the calculator",
                 "share_blog_post failed 3 times", "“forget lesson N”", "“forget rule N”"):
        assert part in text, part
    assert review.build(memory, now=time.time() + 30 * 86400) == ""   # a month on: nothing new to report


def test_old_facts_are_asked_about(memory):
    memory.upsert_fact("The user's AdSense application is under review")
    with memory.lock:
        memory.db.execute("UPDATE facts SET updated=?", (ago(45),))
    assert "Still true?" in review.build(memory) and "noted 45 days ago" in review.build(memory)


def test_sent_once_a_week_and_only_when_there_is_something(memory):
    app, said, t = SimpleNamespace(cfg={}, memory=memory), [], time.time()
    assert not review.weekly(app, said.append, now=t)                 # the clock starts; first one in three days
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Notepad", [])
    assert not review.weekly(app, said.append, now=t + 2 * 86400)
    assert review.weekly(app, said.append, now=t + 3.1 * 86400) and "my writing app is Notepad" in said[0]
    assert not review.weekly(app, said.append, now=t + 5 * 86400)     # not again within the week
    assert LearningReview(SkillContext(config={}, memory=memory)).run().startswith("🧠")


# ---- 7. about himself ----------------------------------------------------------------------------------------------

@pytest.fixture
def me(memory, embedder, tmp_path):
    ctx = SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory)
    ctx.registry = SkillRegistry.discover(ctx, embedder)
    return AboutMe(ctx)


def test_can_you_is_answered_from_the_real_tools(me):
    out = me.run(action="can", about="can you take a screenshot of my second screen")
    assert out.startswith("Yes. These tools of mine do that:") and "send_screenshot" in out
    assert "I have no tool that does that" in me.run(action="can", about="can you brew coffee and iron shirts")


def test_how_it_works_comes_from_the_part_itself(me):
    out = me.run(action="how", about="how does your self repair work")
    assert "Fixing my own problems" in out and "verify" in out
    assert "no written explanation" in me.run(action="how", about="how does your teleporter work")


def test_every_feature_has_an_explanation_and_the_manual_is_complete(me, monkeypatch):
    for title, module in sk.FEATURES:
        assert len(sk._doc(module)) > 80, module
    sent = []
    monkeypatch.setattr(channels, "send_file", lambda p, c="": sent.append(p) or "Telegram")
    assert "sent you my manual on Telegram" in me.run(action="manual")
    text = open(sent[0], encoding="utf-8").read()
    assert "HOW MY PARTS WORK" in text and "- watch_page:" in text and "- fix_problems:" in text
