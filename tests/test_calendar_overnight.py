import datetime as dt
import json
import re

import httpx
import pytest

from conftest import ScriptedLLM
from jarvis import overnight as on
from jarvis.integrations import gcal
from jarvis.llm.router import Router
from jarvis.skills.base import SkillContext, SkillError

TZ = dt.datetime.now().astimezone().tzinfo


@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    tok = tmp_path / "google_token.json"
    tok.write_text(json.dumps({"scope": "https://www.googleapis.com/auth/blogger " + gcal.SCOPE}))
    monkeypatch.setattr(gcal, "_headers", lambda cfg: {"Authorization": "Bearer AT"})
    gcal._CACHE.update(at=0.0, key="", events=[])
    return {"google": {"token": str(tok)}}


class FakeCal:
    def __init__(self):
        self.created, self.deleted = [], []
        self.items = [{"id": "e1", "summary": "Meeting with Kofi", "start": {"dateTime": "2026-11-13T15:00:00+00:00"},
                       "end": {"dateTime": "2026-11-13T16:00:00+00:00"}, "location": "Accra Mall"},
                      {"id": "e2", "summary": "Sister's birthday", "start": {"date": "2026-11-14"}, "end": {"date": "2026-11-15"}},
                      {"id": "e3", "summary": "Old", "status": "cancelled", "start": {"date": "2026-11-14"}}]

    def get(self, url, **kw):
        return httpx.Response(200, json={"items": self.items}, request=httpx.Request("GET", url))

    def post(self, url, json=None, **kw):
        self.created.append(json)
        return httpx.Response(200, json={"id": "new"}, request=httpx.Request("POST", url))

    def delete(self, url, **kw):
        self.deleted.append(url.rsplit("/", 1)[-1])
        return httpx.Response(204, request=httpx.Request("DELETE", url))


def test_reads_events_and_skips_cancelled(signed_in):
    evs = gcal.list_events(signed_in, dt.datetime(2026, 11, 13, tzinfo=TZ), dt.datetime(2026, 11, 20, tzinfo=TZ), http=FakeCal())
    assert [e["title"] for e in evs] == ["Meeting with Kofi", "Sister's birthday"]
    assert evs[1]["all_day"] and "@ Accra Mall" in gcal.fmt(evs[0])


def test_add_timed_and_all_day_events(signed_in):
    cal = FakeCal()
    start = dt.datetime(2026, 11, 20, 15, 0, tzinfo=TZ)
    gcal.add_event(signed_in, "Call the bank", start, http=cal)
    gcal.add_event(signed_in, "Ama's birthday", start, all_day=True, http=cal)
    timed, allday = cal.created
    assert timed["summary"] == "Call the bank" and timed["end"]["dateTime"].startswith("2026-11-20T16:00")
    assert timed["reminders"]["overrides"][0]["minutes"] == 30
    assert allday["start"] == {"date": "2026-11-20"} and allday["end"] == {"date": "2026-11-21"}


def test_api_off_or_not_allowed_explains_the_fix(signed_in):
    class Off:
        def get(self, url, **kw):
            return httpx.Response(403, json={"error": {"message": "Google Calendar API has not been used in project 1"}},
                                  request=httpx.Request("GET", url))
    with pytest.raises(gcal.CalendarError, match="turn on 'Google Calendar API'"):
        gcal.list_events(signed_in, dt.datetime.now(TZ), dt.datetime.now(TZ), http=Off())


def test_skills_use_google_when_linked(signed_in, monkeypatch):
    from jarvis.skills.calendar_skill import AddCalendarEvent, CalendarEvents
    cal = FakeCal()
    monkeypatch.setattr(gcal, "httpx", type("H", (), {"get": cal.get, "post": cal.post, "delete": cal.delete}))
    ctx = SkillContext(config=signed_in)
    assert "Meeting with Kofi (15:00-16:00)" in CalendarEvents(ctx).run(days=7, start_date="2026-11-13") or \
           "Meeting with Kofi" in CalendarEvents(ctx).run(days=7, start_date="2026-11-13")
    out = AddCalendarEvent(ctx).run("Meeting with Ama", "25 December 10am")
    assert "Added to your Google Calendar: Meeting with Ama" in out and cal.created[0]["summary"] == "Meeting with Ama"
    assert AddCalendarEvent.risky and re.search(AddCalendarEvent.triggers, "put my meeting with Kofi on my calendar", re.I)


def test_not_linked_says_how(tmp_path):
    from jarvis.skills.calendar_skill import AddCalendarEvent
    with pytest.raises(SkillError, match="jarvis google-auth"):
        AddCalendarEvent(SkillContext(config={"google": {"token": str(tmp_path / "none")}})).run("x", "friday 3pm")


# ---- overnight ----

def test_night_window_crosses_midnight():
    t = lambda h, m=0: dt.datetime(2026, 11, 12, h, m, tzinfo=TZ)
    assert on.in_window(t(23, 45), "23:30", "07:00") and on.in_window(t(3), "23:30", "07:00")
    assert not on.in_window(t(7, 1), "23:30", "07:00") and not on.in_window(t(14), "23:30", "07:00")


def test_a_job_plans_searches_reads_and_writes_a_report(memory, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from jarvis.skills import web
    monkeypatch.setattr(web.WebSearch, "run", lambda self, q, max_results=5: f"[1] Result for {q}\nhttps://example.com/{len(q)}\nsnippet")
    monkeypatch.setattr(web.FetchPage, "run", lambda self, url, max_chars=6000: f"Page text from {url}: the Tecno Spark 30 costs 2,500 cedis.")
    monkeypatch.setattr(on.time, "sleep", lambda s: None)
    plan = json.dumps({"title": "Best phones under 3000 cedis", "questions": ["best budget phones Ghana 2026", "Tecno Spark 30 price Ghana"]})
    writer = ScriptedLLM([plan, "**Summary:** The Tecno Spark 30 is the best value [1].\n\n## Options\n...\n\nSources:\n[1] https://example.com/29"])
    ctx = SkillContext(config={}, memory=memory, router=Router({"reasoning": [writer]}))
    path = on.run_job({"task": "research the best phones under 3000 cedis"}, ctx)
    text = path.read_text()
    assert path.parent.name == "Tony Reports" and text.startswith("# Best phones under 3000 cedis")
    notes = writer.calls[1]["messages"][0]["content"]
    assert "2,500 cedis" in notes and "[1] https://example.com/" in notes


def test_jobs_wait_for_night_and_are_announced_in_the_morning(memory, tmp_path, monkeypatch):
    clock = {"t": dt.datetime(2026, 11, 12, 14, 0, tzinfo=TZ)}
    ran = []
    report = tmp_path / "r.md"
    report.write_text("# Phones report\n\n*Prepared overnight by Tony.*\n\nThe Spark 30 wins.\n")
    monkeypatch.setattr(on, "run_job", lambda job, ctx, say=None: ran.append(job["task"]) or report)
    said = []
    app = type("A", (), {"cfg": {}, "memory": memory, "router": None})()
    r = on.OvernightRunner(app, said.append, clock=lambda: clock["t"])
    from jarvis.skills.research import OvernightJob
    out = OvernightJob(SkillContext(config={}, memory=memory)).run(task="research phones under 3000 cedis")
    assert "Queued for tonight" in out
    r.tick()
    assert ran == []                                             # 2pm: not yet
    clock["t"] = dt.datetime(2026, 11, 13, 0, 30, tzinfo=TZ)
    r.tick()
    assert ran == ["research phones under 3000 cedis"] and said == []   # done at night, but not announced at 00:30
    clock["t"] = dt.datetime(2026, 11, 13, 7, 5, tzinfo=TZ)
    r.tick()
    assert len(said) == 1 and "overnight report is ready: Phones report" in said[0] and "Spark 30 wins" in said[0]
    r.tick()
    assert len(said) == 1                                        # announced once
    assert "delivered" not in OvernightJob(SkillContext(config={}, memory=memory)).run() and "done" in OvernightJob(SkillContext(config={}, memory=memory)).run()


def test_now_starts_straight_away(memory, tmp_path, monkeypatch):
    report = tmp_path / "r.md"
    report.write_text("# Quick report\n\nAnswer.\n")
    monkeypatch.setattr(on, "run_job", lambda job, ctx, say=None: report)
    said = []
    app = type("A", (), {"cfg": {}, "memory": memory, "router": None})()
    from jarvis.skills.research import OvernightJob
    OvernightJob(SkillContext(config={}, memory=memory)).run(task="look into X", now=True)
    r = on.OvernightRunner(app, said.append, clock=lambda: dt.datetime(2026, 11, 12, 14, 0, tzinfo=TZ))
    r.tick()
    r.tick()
    assert said and "Quick report" in said[0]
