"""'Why don't you remember the publishing plan?': Tony finds what was agreed in the conversations, saves it for real
(asking before each post), says honestly that it was his mistake, and never offers instead of doing."""
import datetime as dt
import re

import pytest

from conftest import ScriptedLLM, call
from jarvis import publish_plan as pp
from jarvis.agent import Agent
from jarvis.agent.loop import offers_tool_instead
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.blog import PLAN_DIRECT, RECALL_DIRECT

AGREED = ("Understood, Sir. I have set up the schedule for one post every 3 hours (8 posts per day). As we agreed, I "
          "will not publish or share anything automatically. I will wait for your explicit approval for each post. "
          "Would you like me to start the next one at 17:42 today?")
COMPLAINT = "Why do you remember about syncing buy don't remember about publishing post every 3 hours"


def ctx(memory):
    return SkillContext(config={"blog": {}}, memory=memory, router=None)


def agent(memory, embedder, replies):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={"blog": {}}, memory=memory, router=router), embedder)
    return Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False), llm


def test_finds_the_agreement_in_old_messages(memory):
    memory.add_message("old", "user", "Publish one post every 3 hours and ask me first")
    memory.add_message("old", "assistant", AGREED)
    got = pp.find_agreed_plan(memory)
    assert got["every_hours"] == 3.0 and got["start"] == "17:42" and "every 3 hours" in got["quote"]


@pytest.mark.parametrize("text,hours", [("let's post 8 articles a day", 3.0), ("publish every two hours", 2.0),
                                        ("I'll publish at 4-hour intervals", 4.0)])
def test_reads_the_ways_people_say_it(memory, text, hours):
    memory.add_message("s", "user", text)
    assert pp.find_agreed_plan(memory)["every_hours"] == hours


def test_ignores_examples_sync_talk_questions_and_stopped_plans(memory):
    memory.add_message("s", "assistant", "Tell me the plan, for example 'one post every 3 hours', and I'll save it.")
    memory.add_message("s", "assistant", "I send drafts into Blogger, 12 drafts per day, one every 20 minutes.")
    memory.add_message("s", "user", "should we publish every 3 hours?")
    assert pp.find_agreed_plan(memory) is None
    memory.add_message("s", "user", "publish every 3 hours")
    memory.add_message("s", "user", "stop the publishing plan")
    assert pp.find_agreed_plan(memory) is None


def test_complaint_gets_the_plan_saved_and_an_honest_answer(memory, embedder):
    memory.add_message("old", "assistant", AGREED)
    a, llm = agent(memory, embedder, [])
    answer = a.run(COMPLAINT)
    assert not llm.calls                                          # answered for real, no model to wriggle out
    plan = pp.get_plan(memory)
    assert plan["every_hours"] == 3.0 and plan["mode"] == "ask" and plan["active"]
    assert "never actually saved it" in answer and "my mistake, not yours" in answer
    assert "ask you before each one" in answer and "never publishes anything" in answer
    assert "delete" not in answer.lower() and "I told you" in answer and "Why do you" not in answer
    nxt = dt.datetime.fromisoformat(plan["next_at"])
    assert nxt.minute == 42 and nxt > dt.datetime.now().astimezone()      # keeps the agreed 17:42 rhythm


def test_when_are_we_publishing_also_recovers_it(memory):
    memory.add_message("old", "assistant", AGREED)
    out = pp.status_text(ctx(memory))
    assert "I've saved it now" in out and pp.get_plan(memory)


def test_nothing_to_recover_says_so_plainly(memory):
    out = pp.recall_text(ctx(memory))
    assert "can't find one" in out and not pp.get_plan(memory)


def test_a_saved_plan_is_never_overwritten_by_old_talk(memory):
    from jarvis.skills.blog import BlogPublishPlan
    BlogPublishPlan(ctx(memory)).run(action="set", every_hours=6)
    memory.add_message("old", "assistant", AGREED)
    assert pp.recover_agreed(memory) is None and pp.get_plan(memory)["every_hours"] == 6.0


@pytest.mark.parametrize("q", [COMPLAINT, "you forgot our publishing schedule",
                               "What about what we said here\n\n" + AGREED, "we agreed a schedule for posting, remember?"])
def test_complaints_are_recognised(q):
    assert re.search(RECALL_DIRECT, q, re.I)


@pytest.mark.parametrize("q", ["don't forget to publish draft 5", "remember to post the cedi story", "publish draft 3",
                               "I forgot my password"])
def test_ordinary_requests_are_not(q):
    assert not re.search(RECALL_DIRECT, q, re.I)


def test_the_two_direct_answers_dont_overlap():
    assert not re.search(PLAN_DIRECT, COMPLAINT, re.I)


def test_offering_a_named_tool_instead_of_calling_it_is_caught():
    bad = ("If you'd like me to set that up now, just let me know and I'll run the `blog_publish_plan` command for you.")
    assert offers_tool_instead(bad, {"blog_publish_plan", "remember"}) == "blog_publish_plan"
    assert offers_tool_instead("Would you like me to send an email?", {"send_email"}) is None
    assert offers_tool_instead("I ran blog_publish_plan.", {"blog_publish_plan"}) is None


def test_agent_acts_instead_of_offering(memory, embedder):
    a, llm = agent(memory, embedder, [
        "If you'd like me to set that up now, just let me know and I'll run the blog_publish_plan command for you.",
        call("blog_publish_plan", '{"action": "set", "every_hours": 3, "mode": "ask"}'),
        "Saved: one post every 3 hours, and I'll ask before each one.",
    ])
    answer = a.run("set up publishing every 3 hours like we discussed, asking me first")
    assert "Saved" in answer and pp.get_plan(memory)["every_hours"] == 3.0
    assert "offered to use it instead" in llm.calls[1]["messages"][-1]["content"]


def test_only_the_complaint_still_gives_the_rhythm(memory):
    memory.add_message("s", "user", COMPLAINT)
    got = pp.find_agreed_plan(memory)
    assert got["every_hours"] == 3.0 and got["role"] == "user"
