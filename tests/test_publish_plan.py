"""The publishing plan is a real, saved thing: Tony can't 'forget' it, can't claim one he never saved, and carries
it out (asking before each post by default)."""
import datetime as dt
import re

import pytest

from conftest import ScriptedLLM, call
from jarvis import publish_plan as pp
from jarvis.agent import Agent
from jarvis.agent.loop import claims_done
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.blog import PLAN_DIRECT, BlogPublishPlan

TZ = dt.timezone(dt.timedelta(hours=0))
AT_3PM = dt.datetime(2026, 11, 12, 15, 0, tzinfo=TZ)


def ctx(memory):
    return SkillContext(config={"blog": {}}, memory=memory, router=None)


def drafts(memory, n=3):
    pd = personal(memory)
    return [pd.add_blog_draft(topic="t", title=f"Story {i}", html="<p>x</p>", labels="[]", social="s", warnings="")
            for i in range(n)]


# ---- the plan itself ---------------------------------------------------------------------------------------------

def test_every_3_hours_from_17_42():
    p = pp.make_plan(3, "ask", "17:42", now=AT_3PM)
    assert p["next_at"].startswith("2026-11-12T17:42")
    text = pp.describe(p, now=AT_3PM)
    assert "one post every 3 hours (up to 8 a day)" in text and "ask you before each one" in text
    assert "today at 17:42" in text


def test_start_time_already_past_means_tomorrow():
    p = pp.make_plan(3, start="9am", now=AT_3PM)
    assert p["next_at"].startswith("2026-11-13T09:00")


def test_missed_slots_collapse_and_quiet_hours_are_respected():
    p = pp.make_plan(3, start="17:42", hours="07:00-22:00", now=AT_3PM)
    late = dt.datetime(2026, 11, 12, 23, 50, tzinfo=TZ)
    assert pp.next_slot(p, late) == dt.datetime(2026, 11, 13, 7, 0, tzinfo=TZ)   # 02:42 is outside: moved to 07:00
    assert pp.next_slot(p, dt.datetime(2026, 11, 12, 18, 0, tzinfo=TZ)).hour == 20


def test_bad_values_are_refused():
    for kw in ({"every_hours": 0}, {"every_hours": 3, "mode": "sometimes"}, {"every_hours": 3, "start": "teatime"},
               {"every_hours": 3, "hours": "morning"}):
        with pytest.raises(ValueError):
            pp.make_plan(**kw, now=AT_3PM)


def test_due_moves_on_once_even_after_a_long_gap(memory):
    pp.save_plan(memory, pp.make_plan(3, start="17:42", now=AT_3PM))
    assert pp.due(memory, AT_3PM) is None
    next_day = dt.datetime(2026, 11, 13, 9, 0, tzinfo=TZ)
    assert pp.due(memory, next_day) is not None
    assert pp.due(memory, next_day) is None                                   # no burst of missed slots
    assert pp.get_plan(memory)["next_at"].startswith("2026-11-13T11:42")


# ---- carrying it out -----------------------------------------------------------------------------------------------

class App:
    def __init__(self, memory):
        self.memory, self.cfg, self.router = memory, {"blog": {}}, None


class Buttons:
    publish_buttons = True

    def __init__(self):
        self.offered = []

    def blog_draft(self, pid):
        self.offered.append(pid)


def test_ask_mode_offers_the_next_draft_and_waits(memory):
    ids = drafts(memory)
    pp.save_plan(memory, pp.make_plan(3, "ask", "now", now=AT_3PM))
    said, out = [], Buttons()
    msg = pp.run_slot(App(memory), said.append, [out], now=AT_3PM + dt.timedelta(minutes=1))
    assert msg and said == [msg] and out.offered == [ids[0]]
    assert f"draft #{ids[0]}" in msg and "Shall I publish it" in msg
    assert personal(memory).get_blog_post(ids[0])["status"] == "draft"          # nothing published without a yes
    # not answered by the next slot: the same draft is offered again, not a new one
    msg2 = pp.run_slot(App(memory), said.append, [out], now=AT_3PM + dt.timedelta(hours=3, minutes=2))
    assert "still waiting" in msg2 and out.offered == [ids[0], ids[0]]
    # skipped: the plan moves on
    pp.note_skipped(memory, ids[0])
    pp.run_slot(App(memory), said.append, [out], now=AT_3PM + dt.timedelta(hours=6, minutes=2))
    assert out.offered[-1] == ids[1]


def test_auto_mode_publishes_and_reports(memory, monkeypatch):
    ids = drafts(memory, 1)
    from jarvis.skills import blog
    done = []
    monkeypatch.setattr(blog.BlogPublish, "run", lambda self, **kw: done.append(kw) or "Published “Story 0” and shared it.")
    pp.save_plan(memory, pp.make_plan(3, "auto", "now", now=AT_3PM))
    said = []
    pp.run_slot(App(memory), said.append, [], now=AT_3PM + dt.timedelta(minutes=1))
    assert done == [{"draft_id": ids[0]}] and "Published" in said[0] and "Next one" in said[0]


def test_no_drafts_left_says_so(memory):
    pp.save_plan(memory, pp.make_plan(3, "ask", "now", now=AT_3PM))
    said = []
    pp.run_slot(App(memory), said.append, [], now=AT_3PM + dt.timedelta(minutes=1))
    assert "no drafts waiting" in said[0]


def test_paused_plan_does_nothing(memory):
    drafts(memory)
    BlogPublishPlan(ctx(memory)).run(action="set", every_hours=3, start="now")
    BlogPublishPlan(ctx(memory)).run(action="pause")
    assert pp.run_slot(App(memory), lambda m: None, [], now=dt.datetime.now().astimezone() + dt.timedelta(days=1)) is None


# ---- the tool -------------------------------------------------------------------------------------------------------

def test_show_without_a_plan_is_honest(memory):
    out = BlogPublishPlan(ctx(memory)).run()
    assert "no publishing plan saved" in out and "I was wrong" in out and "never publishes" in out


def test_set_with_per_day_then_show(memory):
    out = BlogPublishPlan(ctx(memory)).run(action="set", per_day=8, start="17:42")
    assert out.startswith("Saved.") and "every 3 hours" in out
    assert "ask you before each one" in BlogPublishPlan(ctx(memory)).run()
    assert "every 3 hours" in pp.prompt_line(memory)


def test_auto_mode_needs_approval_ask_mode_doesnt(memory):
    sk = BlogPublishPlan(ctx(memory))
    assert sk.is_risky({"action": "set", "every_hours": 3, "mode": "auto"})
    assert not sk.is_risky({"action": "set", "every_hours": 3, "mode": "ask"})
    assert not sk.is_risky({})


def test_stop_deletes_it(memory):
    BlogPublishPlan(ctx(memory)).run(action="set", every_hours=3)
    assert "deleted" in BlogPublishPlan(ctx(memory)).run(action="stop") and not pp.get_plan(memory)


@pytest.mark.parametrize("q", ["When are we publishing news again", "You have a schedule for publishing \n\nWhen is that",
                               "what's the publishing plan?", "when do we publish next?"])
def test_status_questions_are_answered_from_the_saved_plan(q):
    assert re.search(PLAN_DIRECT, q, re.I)


@pytest.mark.parametrize("q", ["set a publishing schedule of one post every 3 hours", "stop the publishing plan",
                               "What about what we said here: I have set up the schedule for one post every 3 hours",
                               "publish draft 12"])
def test_instructions_go_to_the_model_not_the_direct_answer(q):
    assert not re.search(PLAN_DIRECT, q, re.I)


def test_the_pasted_agreement_offers_the_plan_tool(memory, embedder):
    reg = SkillRegistry.discover(ctx(memory), embedder)
    q = ("What about what we said here: Understood, Sir. I have set up the schedule for one post every 3 hours (8 "
         "posts per day). I will wait for your explicit approval for each post")
    assert "blog_publish_plan" in [s.name for s in reg.select(q, 6)]


def test_plan_shows_in_every_turns_context(memory):
    from jarvis.proactive import Proactive
    BlogPublishPlan(ctx(memory)).run(action="set", every_hours=3, start="17:42")
    assert "Standing plan the user agreed" in Proactive(memory).prompt_context()


# ---- the claim that started this ------------------------------------------------------------------------------------

def test_claiming_a_schedule_without_a_tool_is_caught():
    assert claims_done("Understood, Sir. I have set up the schedule for one post every 3 hours (8 posts per day).")
    assert claims_done("I'll keep an eye on the time and prompt you when we reach those 3-hour intervals.")
    assert not claims_done("You have 35 drafts queued in Blogger.")


def test_agent_saves_the_plan_instead_of_just_saying_so(memory, embedder):
    llm = ScriptedLLM([
        "Understood, Sir. I have set up the schedule for one post every 3 hours. I'll prompt you at each interval.",
        call("blog_publish_plan", '{"action": "set", "every_hours": 3, "mode": "ask", "start": "17:42"}'),
        "Saved: one post every 3 hours, and I'll ask you before each one. First at 17:42.",
    ])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={"blog": {}}, memory=memory, router=router), embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    answer = agent.run("Let's publish one post every 3 hours and you ask me before each one, starting 17:42")
    assert "Saved" in answer and pp.get_plan(memory)["every_hours"] == 3.0
    nudge = llm.calls[1]["messages"][-1]["content"]
    assert "called no tool" in nudge and "blog_publish_plan" in nudge
