import datetime as dt
import json
from zoneinfo import ZoneInfo

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.learning import capture_schedule
from jarvis.llm.router import Router
from jarvis.memory.schedule import schedule
from jarvis.proactive import Proactive
from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills import interaction, schedule_skills as ss, tasks
from jarvis.timeparse import TimeParseError, humanize_delta, parse_when

TZ = ZoneInfo("Africa/Accra")
NOW = dt.datetime(2026, 11, 5, 14, 0, tzinfo=TZ)  # a Thursday


# ---------- time parsing ----------
@pytest.mark.parametrize("text,want,has_time", [
    ("friday 5pm", "2026-11-06 17:00", True), ("next friday", "2026-11-13 00:00", False),
    ("next monday at 9", "2026-11-09 09:00", True), ("tomorrow at 3", "2026-11-06 15:00", True),
    ("in 3 days", "2026-11-08 00:00", False), ("in 45 minutes", "2026-11-05 14:45", True),
    ("20 Nov", "2026-11-20 00:00", False), ("November 20th 2026 10:30am", "2026-11-20 10:30", True),
    ("20/11/2026 17:00", "2026-11-20 17:00", True), ("1 Feb", "2027-02-01 00:00", False),
    ("end of the month", "2026-11-30 00:00", False), ("tonight", "2026-11-05 20:00", True),
    ("thursday 10am", "2026-11-12 10:00", True), ("thursday 6pm", "2026-11-05 18:00", True),
    ("2026-11-30 23:59", "2026-11-30 23:59", True), ("day after tomorrow morning", "2026-11-07 09:00", True),
    ("Thu 5 Nov 10am", "2026-11-05 10:00", True),
])
def test_parse_when(text, want, has_time):
    w = parse_when(text, NOW)
    assert w.at.strftime("%Y-%m-%d %H:%M") == want and w.has_time is has_time


def test_parse_flags_weekday_date_mismatch_and_mdy():
    w = parse_when("Sunday 30 November", NOW)
    assert "Monday" in w.warning and w.at.day == 30
    assert parse_when("3/1/2027", NOW, day_first=False).at.month == 3
    with pytest.raises(TimeParseError):
        parse_when("whenever really", NOW)


def test_humanize_delta():
    assert humanize_delta(NOW + dt.timedelta(days=3, hours=2), NOW) == "in 3 days 2h"
    assert humanize_delta(NOW - dt.timedelta(minutes=40), NOW) == "40 min ago"


# ---------- schedule store ----------
def test_recurrence_and_conflicts(memory):
    st = schedule(memory)
    mon = dt.datetime(2026, 11, 2, 9, 0, tzinfo=TZ)
    st.add("Lecture", mon, "class", mon + dt.timedelta(hours=2), recurrence="weekly", until=mon + dt.timedelta(days=21))
    st.add("Standup", mon, "meeting", mon + dt.timedelta(minutes=15), recurrence="weekdays")
    occ = st.agenda(mon, mon + dt.timedelta(days=40))
    lectures = [o["occ_start"].date().isoformat() for o in occ if o["title"] == "Lecture"]
    assert lectures == ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23"]
    standups = [o["occ_start"].weekday() for o in occ if o["title"] == "Standup"]
    assert 5 not in standups and 6 not in standups
    clash = st.conflicts(dt.datetime(2026, 11, 9, 10, 0, tzinfo=TZ), dt.datetime(2026, 11, 9, 12, 0, tzinfo=TZ))
    assert [c["title"] for c in clash] == ["Lecture"]


def test_alerts_fire_once_and_catch_up_without_spam(memory):
    st = schedule(memory)
    due = NOW + dt.timedelta(days=5)
    st.add("Thesis", due, "deadline")  # default warnings: 3d, 1d, 3h, due
    assert st.due_alerts(NOW) == []
    late = due - dt.timedelta(hours=2)  # Jarvis was closed: 3d, 1d and 3h warnings all passed
    fired = st.due_alerts(late)
    assert len(fired) == 1 and fired[0]["offset"] == 180
    assert st.due_alerts(late + dt.timedelta(minutes=5)) == []
    assert st.due_alerts(due + dt.timedelta(minutes=1))[0]["offset"] == 0


def test_update_rearms_alerts(memory):
    st = schedule(memory)
    iid = st.add("Exam", NOW + dt.timedelta(hours=1), "exam", remind=[120])
    assert len(st.due_alerts(NOW)) == 1
    st.update(iid, start=NOW + dt.timedelta(days=2, hours=1))
    assert st.due_alerts(NOW + dt.timedelta(days=2)) and st.get(iid)["start"].startswith("2026-11-07")


# ---------- skills ----------
@pytest.fixture
def ctx(memory):
    return SkillContext(memory=memory, config={})


def test_add_schedule_item_reports_clash_and_mismatch(ctx):
    add = ss.AddScheduleItem(ctx)
    out = add.run(title="Statistics lecture", kind="class", when="next monday 10am", end="12:00", recurrence="weekly", location="LT2")
    assert "repeating weekly" in out and "10:00 to 12:00" in out and "Warnings: 30min" in out
    clash = add.run(title="Dentist", kind="appointment", when="next monday 11am")
    assert "CLASH with: Statistics lecture" in clash
    odd = add.run(title="Essay", kind="deadline", when="Sunday 30 November")
    assert "CHECK WITH THE USER" in odd and "23:59" in odd and "Warnings: 3d, 1d, 3h, at the time" in odd
    with pytest.raises(SkillError, match="clearer form"):
        add.run(title="x", when="sometime soonish")


def test_list_schedule_merges_sources(ctx, memory):
    today = dt.date.today()
    ss.AddScheduleItem(ctx).run(title="Gym", kind="event", when="today 23:30", duration_minutes=20)
    tasks.AddTask(ctx).run(title="Submit form", due="today")
    memory.add_reminder("call mum", dt.datetime.now().astimezone() + dt.timedelta(minutes=5)) if dt.datetime.now().hour < 23 else None
    out = ss.ListSchedule(ctx).run(range="today")
    assert today.strftime("%A %d %B") in out and "Gym" in out and "task due  Submit form" in out


def test_list_deadlines_countdown_and_overdue(ctx):
    ss.AddScheduleItem(ctx).run(title="Thesis", kind="deadline", when="in 10 days")
    tasks.AddTask(ctx).run(title="Old bill", due="yesterday")
    out = ss.ListDeadlines(ctx).run().splitlines()
    assert out[0].startswith("OVERDUE Old bill") and "Thesis [deadline]" in out[1] and "in 1" in out[1]


def test_update_and_delete(ctx):
    out = ss.AddScheduleItem(ctx).run(title="Interview", kind="meeting", when="next tuesday 10am", end="11:00")
    iid = int(out.split("#")[1].split(":")[0])
    up = ss.UpdateScheduleItem(ctx).run(item_id=iid, when="next tuesday 2pm")
    assert "14:00" in up
    it = schedule(ctx.memory).get(iid)
    assert it["end"][11:16] == "15:00"  # duration kept
    d = ss.DeleteScheduleItem(ctx)
    assert d.risky and "Interview" in d.describe_call({"item_id": iid})
    d.run(item_id=iid)
    with pytest.raises(SkillError):
        ss.UpdateScheduleItem(ctx).run(item_id=iid, title="x")


def test_find_free_time(ctx):
    ss.AddScheduleItem(ctx).run(title="Lab", kind="class", when="next wednesday 9am", end="11:00")
    ss.AddScheduleItem(ctx).run(title="Shift", kind="shift", when="next wednesday 13:00", end="17:00")
    ss.AddScheduleItem(ctx).run(title="Report", kind="deadline", when="next wednesday 12:00")  # deadlines aren't busy time
    out = ss.FindFreeTime(ctx).run(date="next wednesday")
    assert "08:00-09:00 (60 min), 11:00-13:00 (120 min), 17:00-20:00 (180 min)" in out


def test_followups(ctx):
    out = ss.ScheduleFollowup(ctx).run(question="How did the Acme interview go?", when="tomorrow")
    assert "18:00" in out
    ss.ScheduleFollowup(ctx).run(question="How did the Acme interview go?", when="tomorrow")  # deduped
    assert ss.ListFollowups(ctx).run().count("Acme") == 1


def test_ask_user(ctx):
    s = interaction.AskUser(ctx)
    assert s.always_offer and "isn't available" in s.run(question="Which file?")
    ctx.ask = lambda q, opts: opts[1]
    assert s.run(question="Which?", options=["a", "b"]) == "The user answered: b"


# ---------- proactive ----------
def test_greeting_and_tick(memory):
    st = schedule(memory)
    now = dt.datetime.now().astimezone().replace(hour=8, minute=0, second=0, microsecond=0)
    st.add("Data structures exam", now + dt.timedelta(days=1), "exam", remind=[1440, 120])
    st.add("Team meeting", now + dt.timedelta(hours=3), "meeting", now + dt.timedelta(hours=4), remind=[30])
    st.add_followup("How did the dentist visit go?", now - dt.timedelta(minutes=5))
    p = Proactive(memory)
    g = p.greeting(now)
    assert g.startswith("Good morning!") and "Team meeting (11:00)" in g and "Data structures exam in 1 day" in g
    assert g.endswith("How did the dentist visit go?")
    msgs = p.tick(now)
    assert any("Data structures exam" in m and alert for m, alert in msgs)
    assert p.tick(now + dt.timedelta(hours=2, minutes=31))[0][0].startswith("📅 In 30 min: Team meeting")


def test_followups_are_rate_limited(memory):
    st = schedule(memory)
    for q in ("How was the trip?", "Did the visa come through?"):
        st.add_followup(q, NOW - dt.timedelta(hours=1))
    p = Proactive(memory, followup_gap_minutes=30)
    assert [m for m, _ in p.tick(NOW)] == ["How was the trip?"]
    assert p.tick(NOW + dt.timedelta(minutes=10)) == []
    assert [m for m, _ in p.tick(NOW + dt.timedelta(minutes=31))] == ["Did the visa come through?"]


def test_prompt_context(memory):
    now = dt.datetime.now().astimezone()
    schedule(memory).add("Thesis", now + dt.timedelta(days=4), "deadline")
    ctx_text = Proactive(memory).prompt_context(now)
    assert "Deadlines: Thesis" in ctx_text and "in 4 days" in ctx_text


# ---------- automatic capture ----------
def test_capture_schedule_dedupes_and_skips_past(memory):
    later = (dt.date.today() + dt.timedelta(days=9)).isoformat()
    mem = {"schedule": [{"title": "Thesis submission", "kind": "deadline", "when": later},
                        {"title": "Old thing", "kind": "event", "when": "2001-01-01 10:00"}],
           "followups": [{"question": "How did the thesis submission go?", "when": later + " 20:00"}]}
    ev = capture_schedule(memory, mem)
    assert [k for k, _ in ev] == ["scheduled", "followup"]
    assert ev[0][1]["start"].hour == 23  # date-only deadline -> end of day
    assert capture_schedule(memory, {"schedule": mem["schedule"][:1], "followups": []}) == []


def test_agent_auto_captures_deadline_and_uses_injected_messages(memory, embedder):
    later = (dt.date.today() + dt.timedelta(days=12)).isoformat()
    utility = ScriptedLLM([json.dumps({"facts": [], "schedule": [{"title": "Project report", "kind": "deadline", "when": later}],
                                       "followups": []})] + ['{"facts": []}'] * 5)
    llm = ScriptedLLM(["Good luck with it!", "Noted."])
    events = []
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    p = Proactive(memory)
    agent = Agent(Router({"chat": [llm], "utility": [utility]}), reg, memory, lambda d: True,
                  on_event=lambda k, d: events.append((k, d)), context_provider=p.prompt_context)
    agent.run(f"My project report is due on {later}")
    agent.wait_background(5)
    assert ("scheduled", ) == tuple(k for k, _ in events if k == "scheduled")
    agent.inject_assistant("How did the dentist go?")
    agent.run("It went fine")
    sent = llm.calls[-1]["messages"]
    assert "Deadlines: Project report" in sent[0]["content"]
    assert sent[-2] == {"role": "assistant", "content": "How did the dentist go?"} and sent[-1]["content"] == "It went fine"


def test_system_prompt_says_act_now_and_ask_only_when_stuck(memory, embedder):
    llm = ScriptedLLM(["ok"])
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{}'])]}), reg, memory, lambda d: True, learn=False).run("hi")
    system = llm.calls[0]["messages"][0]["content"]
    assert "DO IT NOW" in system and "ONLY if you truly cannot act" in system
    assert "ask_user" in [t["function"]["name"] for t in llm.calls[0]["tools"]]   # still there for when he's truly stuck


def test_tasks_and_reminders_accept_natural_dates(ctx):
    from jarvis.skills.reminders import SetReminder
    out = tasks.AddTask(ctx).run(title="Essay", due="next friday")
    assert "due 20" in out
    assert "Reminder #1 set for" in SetReminder(ctx).run(text="call Ama", at="tomorrow at 9")
