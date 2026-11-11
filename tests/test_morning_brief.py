import datetime as dt
import json
import time

import pytest

from conftest import ScriptedLLM
from jarvis import morning_brief as mb
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.scheduler import DailyJob
from jarvis.skills.base import SkillContext

NOW = dt.datetime(2026, 11, 9, 7, 0, tzinfo=dt.timezone.utc).astimezone()


def _ctx(memory, router=None, **briefing):
    cfg = {"briefing": {"news_count": 0, **briefing}, "user": {}, "planning": {"enabled": False}}
    return SkillContext(config=cfg, memory=memory, router=router)


def _no_web(monkeypatch):
    monkeypatch.setattr("jarvis.skills.knowledge.News.run", lambda self, **kw: "- Black Stars win")


def test_brief_without_any_ai_or_setup(memory, monkeypatch):
    _no_web(monkeypatch)
    personal(memory).add_task(title="Submit visa form", due=NOW.date().isoformat(), priority="high")
    personal(memory).add_task(title="Pay rent", due=(NOW.date() - dt.timedelta(days=2)).isoformat())
    b = mb.build_brief(_ctx(memory), now=NOW)  # no router at all
    assert b["text"].startswith("Good morning! Here's your brief for Monday 09 November.")
    assert "OVERDUE: Pay rent" in b["text"] and "Due today: Submit visa form" in b["text"]
    assert "👉" not in b["text"]  # no AI: no focus line, but the brief still arrives
    assert "Weather" not in b["text"] and "email" not in b["text"].lower()  # not set up: skipped quietly


def test_failing_and_slow_sections_dont_block_the_brief(memory, monkeypatch):
    real = mb._sections

    def sections(ctx, now, n):
        fns = real(ctx, now, n)
        fns["news"] = lambda: (_ for _ in ()).throw(RuntimeError("feed down"))
        fns["birthdays"] = lambda: time.sleep(3) or "never shown"
        fns["reminders"] = lambda: "- 09:00 call the bank"
        return fns
    monkeypatch.setattr(mb, "_sections", sections)
    t0 = time.monotonic()
    b = mb.build_brief(_ctx(memory, news_count=4, section_timeout=0.5), now=NOW)
    assert time.monotonic() - t0 < 2.5  # didn't wait for the slow section
    assert "call the bank" in b["text"] and "never shown" not in b["text"] and "feed down" not in b["text"]


def test_focus_line_when_an_ai_answers(memory, monkeypatch):
    _no_web(monkeypatch)
    personal(memory).add_task(title="Finish thesis chapter", due=NOW.date().isoformat())
    router = Router({"chat": [ScriptedLLM(["Start with the thesis chapter while your mind is fresh."])]})
    b = mb.build_brief(_ctx(memory, router), now=NOW)
    assert "👉 Start with the thesis chapter" in b["text"]
    assert "Start with the thesis chapter" in b["speech"] and len(b["speech"]) < 400


def test_spoken_version_is_short(memory, monkeypatch):
    _no_web(monkeypatch)
    for i in range(6):
        personal(memory).add_task(title=f"Task {i}", due=NOW.date().isoformat())
    b = mb.build_brief(_ctx(memory, news_count=4, focus_line=False), now=NOW)
    assert b["speech"].startswith("Good morning.") and "Black Stars" not in b["speech"]  # headlines aren't read out
    assert len(b["speech"]) < len(b["text"])


def test_planning_question_is_folded_in_once(memory, monkeypatch):
    _no_web(monkeypatch)
    ctx = _ctx(memory, focus_line=False)
    ctx.config["planning"] = {"enabled": True}
    b = mb.build_brief(ctx, now=NOW, ask_plan=True)
    assert "What's your plan for today?" in b["text"] and "plan for today" in b["speech"]
    from jarvis.memory.planning import plans
    assert plans(memory).get(NOW.date())["asked_morning"]  # the separate morning question won't repeat it
    assert "What's your plan" not in mb.build_brief(ctx, now=NOW, ask_plan=True)["text"]


def test_daily_job_cutoff(tmp_path):
    job = DailyJob("07:00", lambda: None, tmp_path / "last", until="13:00")
    assert job.due(dt.datetime(2026, 11, 9, 7, 5)) and job.due(dt.datetime(2026, 11, 9, 12, 59))
    assert not job.due(dt.datetime(2026, 11, 9, 6, 59))
    assert not job.due(dt.datetime(2026, 11, 9, 21, 0))  # starting Tony at 9pm doesn't send a "morning" brief
    job.mark(dt.datetime(2026, 11, 9, 7, 5))
    assert not job.due(dt.datetime(2026, 11, 9, 8, 0))  # once a day


def test_runtime_delivers_brief_with_spoken_version(memory, monkeypatch):
    _no_web(monkeypatch)
    from jarvis.runtime import Runtime

    class Out:
        accepts_speech = True

        def __init__(self):
            self.got = []

        def notify(self, text, alert, speech=None):
            self.got.append((text, alert, speech))

    class Plain:
        def __init__(self):
            self.got = []

        def notify(self, text, alert):
            self.got.append((text, alert))

    class Agent:
        injected = []

        def inject_assistant(self, t):
            self.injected.append(t)

    app = type("App", (), {"cfg": _ctx(memory).config, "memory": memory, "router": None, "agent": Agent()})()
    web_out, telegram = Out(), Plain()
    Runtime(app, [web_out, telegram]).brief_now()
    text, alert, speech = web_out.got[0]
    assert text.startswith("Good ") and speech.startswith("Good ") and alert
    assert telegram.got[0][0] == text  # plain outputs get the full text
    assert json.loads(memory.kv_get("brief:today"))["text"] == text


def test_dashboard_shows_todays_brief_and_new_messages(memory, embedder, monkeypatch):
    import httpx
    from test_web import make_app
    from jarvis.integrations import web

    app = make_app(memory, embedder, ["hi"])
    memory.kv_set("brief:today", json.dumps({"date": dt.date.today().isoformat(), "text": "Good morning! brief",
                                             "speech": "Good morning."}))
    srv = web.DashboardServer(app, "127.0.0.1", 0)
    web._show_todays_brief(app, srv.dashboard.inbox)
    srv.dashboard.inbox.notify("⏰ Reminder: call the bank", True)
    srv.start()
    try:
        inbox = httpx.get(srv.url + "/api/state", timeout=5).json()["inbox"]
    finally:
        srv.stop()
    h = dt.datetime.now().hour
    part = "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"
    assert [m["text"] for m in inbox["messages"]] == [f"{part}! brief", "⏰ Reminder: call the bank"]
    assert inbox["messages"][0]["speech"] == f"{part}." and inbox["boot"]


def test_replayed_brief_greets_for_the_current_time(memory, embedder, monkeypatch):
    from test_web import make_app
    from jarvis.integrations import web

    class Evening(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 11, 9, 19, 30)

    monkeypatch.setattr(dt, "datetime", Evening)
    app = make_app(memory, embedder, ["hi"])
    memory.kv_set("brief:today", json.dumps({"date": dt.date.today().isoformat(),
                                             "text": "Good morning! Here's your brief.", "speech": "Good morning. Two tasks."}))
    inbox = web.WebOutput()
    web._show_todays_brief(app, inbox)
    m = inbox.recent()["messages"][0]
    assert m["text"] == "Good evening! Here's your brief." and m["speech"] == "Good evening. Two tasks."


def test_asking_what_we_have_today_gives_the_full_brief_directly(memory, embedder, monkeypatch):
    import re

    from jarvis.skills.briefing import DailyBriefing
    for q in ("what do we have today", "What do we have today?", "Good morning Tony", "brief me", "what's on today",
              "what does my day look like", "what's my plan for today", "what do I have today, Tony?"):
        assert re.search(DailyBriefing.direct, q, re.I), q
    for q in ("what do we have to do to fix the blog", "good morning, can you write a blog post about the cedi"):
        assert not re.search(DailyBriefing.direct, q, re.I), q
    from test_web import make_app
    app = make_app(memory, embedder, ["the model should not be asked"])
    monkeypatch.setattr("jarvis.morning_brief.build_brief", lambda ctx, **k: {"text": "Good morning, Sir! Here's your brief.\n📅 Today\n- Meeting with Kofi", "speech": "x"})
    out = app.agent.run("what do we have today")
    assert out.startswith("Good morning, Sir! Here's your brief.") and "Meeting with Kofi" in out and "Relay" not in out


def test_brief_comes_with_the_first_message_of_the_day(memory, embedder, monkeypatch):
    import datetime as dt

    from test_web import make_app
    app = make_app(memory, embedder, ["Sure, here's a joke.", "Here's another.", "Yesterday's thing.", "ok"])
    calls = []
    app.agent.first_brief = lambda: calls.append(1) or "Good morning, Sir! Here's your brief.\n📅 Today\n- Meeting with Kofi"
    out = app.agent.run("tell me a joke")
    assert out.startswith("Good morning, Sir! Here's your brief.") and out.endswith("Sure, here's a joke.")
    assert app.agent.run("another one") == "Here's another."           # only the first message of the day
    assert calls == [1]
    memory.kv_set("brief:first_day", "2000-01-01")                   # a new day
    app.agent.run("what do we have today")                           # asking for the brief: given once, not twice
    assert calls == [1]                                               # the brief itself answered it, once


def test_fixed_time_and_first_message_modes(memory, embedder):
    from jarvis.app import build_app  # noqa: F401  (build_app wires first_brief only when time is 'first')
    from test_web import make_app
    app = make_app(memory, embedder, ["ok"])
    assert app.agent.first_brief is None and app.agent.run("hi") == "ok"
