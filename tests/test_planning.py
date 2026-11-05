import datetime as dt
import json

import pytest

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.memory.planning import plans
from jarvis.memory.schedule import schedule
from jarvis.planner import Item, place
from jarvis.proactive import Proactive
from jarvis.skills import SkillContext, SkillError
from jarvis.skills import planning_skills as pl
from jarvis.skills import schedule_skills as ss

TZ = dt.datetime.now().astimezone().tzinfo
D = dt.date.today()


def at(h, m=0, day=D):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=TZ)


# ---------- deterministic placement ----------
def test_place_respects_fixed_priority_and_buffers():
    busy = [(at(10), at(12), "Lecture"), (at(14), at(15), "Shift")]
    items = [Item("Emails", 30, 3, order=0), Item("Thesis ch.2", 90, 1, order=1), Item("Gym", 60, 2, at=at(18), order=2)]
    r = place(items, busy, at(8), at(21))
    got = [(p["title"], p["start"].strftime("%H:%M"), p["end"].strftime("%H:%M")) for p in r.placed]
    # Thesis (priority 1) takes the first slot; the 20-min gap before the lecture is too short for Emails (+10 min buffer),
    # so Emails goes right after the lecture; Gym keeps the user's own time.
    assert got == [("Thesis ch.2", "08:00", "09:30"), ("Emails", "12:00", "12:30"), ("Gym", "18:00", "19:00")]
    assert not r.unplaced and not r.clashes
    for p in r.placed:  # nothing overlaps a fixed commitment
        assert all(not (s < p["end"] and e > p["start"]) for s, e, _ in busy)


def test_place_reports_unplaced_and_clashes():
    busy = [(at(9), at(20), "Conference")]
    r = place([Item("Read", 120, 1), Item("Call mum", 30, 2, at=at(12))], busy, at(8), at(21))
    assert [u.title for u in r.unplaced] == ["Read"]
    assert r.clashes and "Call mum (12:00) overlaps Conference" in r.clashes[0]


def test_place_starts_after_now():
    r = place([Item("Task", 30, 1)], [], at(8), at(21), now=at(13, 7))
    assert r.placed[0]["start"] == at(13, 15)


# ---------- plan_my_day ----------
@pytest.fixture
def ctx(memory):
    return SkillContext(memory=memory, config={"planning": {"day_start": "08:00", "day_end": "21:00"}})


def _items(*rows):
    return json.dumps({"items": [dict(zip(("title", "minutes", "priority", "at"), r)) for r in rows]})


def test_plan_my_day_blocks_around_commitments(ctx):
    ss.AddScheduleItem(ctx).run(title="Lecture", kind="class", when="tomorrow 10:00", end="12:00")
    llm = ScriptedLLM([_items(("Thesis chapter 2", 120, 1, None), ("Gym", 60, 3, "18:00"), ("Reply emails", 30, 2, None))])
    ctx.router = Router({"chat": [llm]})
    out = pl.PlanMyDay(ctx).run(plan="Thesis chapter 2 first, emails, gym at 6", day="tomorrow")
    assert "[fixed] Lecture" in out and "08:00-10:00  Thesis chapter 2" in out and "18:00-19:00  Gym (your time)" in out
    assert "Lecture" in llm.calls[0]["messages"][0]["content"]  # model told what's already fixed
    tomorrow = D + dt.timedelta(days=1)
    p = plans(ctx.memory).get(tomorrow)
    assert [i["title"] for i in p["items"]][0] == "Thesis chapter 2"
    blocks = [o for o in schedule(ctx.memory).agenda(at(0, day=tomorrow), at(23, day=tomorrow)) if o["kind"] == "plan"]
    assert len(blocks) == 3 and json.loads(blocks[0]["remind"]) == [5]
    # plan blocks are flexible: a new appointment over them is not a hard clash
    assert "CLASH" not in ss.AddScheduleItem(ctx).run(title="Dentist", kind="appointment", when="tomorrow 8:30")


def test_replanning_replaces_old_blocks(ctx):
    ctx.router = Router({"chat": [ScriptedLLM([_items(("A", 60, 1, None)), _items(("B", 60, 1, None))])]})
    pl.PlanMyDay(ctx).run(plan="A", day="tomorrow")
    pl.PlanMyDay(ctx).run(plan="B", day="tomorrow")
    t = D + dt.timedelta(days=1)
    titles = [o["title"] for o in schedule(ctx.memory).agenda(at(0, day=t), at(23, day=t)) if o["kind"] == "plan"]
    assert titles == ["B"]


def test_plan_without_model_uses_heuristic(ctx):
    out = pl.PlanMyDay(ctx).run(plan="revise for exam, do laundry and call Kofi", day="tomorrow")
    assert "revise for exam" in out and "do laundry" in out and "call Kofi" in out


def test_overfull_day_reports_what_didnt_fit(ctx):
    ctx.router = Router({"chat": [ScriptedLLM([_items(*[(f"Job {i}", 240, 1, None) for i in range(5)])])]})
    out = pl.PlanMyDay(ctx).run(plan="lots", day="tomorrow")
    assert "Didn't fit today" in out


# ---------- review ----------
def test_review_completes_carries_and_streaks(ctx):
    pd = personal(ctx.memory)
    pd.add_task("Thesis chapter 2")
    yesterday = D - dt.timedelta(days=1)
    plans(ctx.memory).save_plan(yesterday, "x", [{"title": "Old win", "status": "done"}])
    plans(ctx.memory).mark(yesterday, reviewed=1)
    ctx.router = Router({"chat": [ScriptedLLM([_items(("Thesis chapter 2", 60, 1, None), ("Laundry", 30, 3, None), ("Call bank", 15, 2, None))])]})
    pl.PlanMyDay(ctx).run(plan="...")
    numbering = [i["title"] for i in plans(ctx.memory).get(D)["items"]]
    n = {t: numbering.index(t) + 1 for t in numbering}
    out = pl.ReviewMyDay(ctx).run(done=[n["Thesis chapter 2"]], drop=[n["Laundry"]], notes="tired")
    assert "1/3 done" in out and "Carried to tomorrow as tasks: Call bank" in out and "Dropped: Laundry" in out
    assert "Planning streak: 2 days" in out
    assert pd.list_tasks("done")[0]["title"] == "Thesis chapter 2"  # matching task completed
    carried = [t for t in pd.list_tasks("open") if t["title"] == "Call bank"][0]
    assert carried["due"] == (D + dt.timedelta(days=1)).isoformat()
    assert "✓" in pl.ShowDayPlan(ctx).run() and "→" in pl.ShowDayPlan(ctx).run()
    with pytest.raises(SkillError, match="items 1-3"):
        pl.ReviewMyDay(ctx).run(done=[9])


# ---------- proactive ritual ----------
CFG = {"planning": {"enabled": True, "morning_time": "07:30", "evening_time": "20:30"}}


def test_morning_question_once_and_in_greeting(memory):
    schedule(memory).add("Lecture", at(10), "class", at(12))
    p = Proactive(memory, config=CFG)
    assert p.tick(at(7, 0)) == []
    msgs = p.tick(at(7, 45))
    assert len(msgs) == 1 and "What's your plan for today?" in msgs[0][0] and "Lecture at 10:00" in msgs[0][0]
    assert p.tick(at(8, 0)) == []  # asked once


def test_greeting_asks_for_plan_instead_of_followup(memory):
    schedule(memory).add_followup("How was the trip?", at(6))
    p = Proactive(memory, config=CFG)
    g = p.greeting(at(8))
    assert g.endswith("I'll block out your day.") and "trip" not in g
    assert schedule(memory).due_followups(at(8))  # follow-up kept for later


def test_evening_review_question(ctx, memory):
    ctx.router = Router({"chat": [ScriptedLLM([_items(("Write report", 60, 1, None))])]})
    pl.PlanMyDay(ctx).run(plan="report")
    p = Proactive(memory, config=CFG)
    assert all("How did today go" not in m for m, _ in p.tick(at(19)))
    msg = [m for m, _ in p.tick(at(20, 45)) if "How did today go" in m]
    assert msg and "Write report" in msg[0] and "Which numbers" in msg[0]
    assert not [m for m, _ in p.tick(at(21)) if "How did today go" in m]


def test_planning_disabled(memory):
    assert Proactive(memory, config={"planning": {"enabled": False}}).tick(at(8)) == []
