"""'I've always told Tony to fetch trending news, save it in the Blogger folder and sync 20 drafts to Blogger every
day ... but most of the time he tells me he has no drafts to publish.' The daily drafting was off unless set by hand
(blog.daily_draft_time ""), wrote 1 draft a day, and Tony had no way to save the order when he was given it. Now it's
a saved standing order, on by default at 12 a day (the user's choice), spread over the day; Blogger takes as many a day as it writes; and
a publishing slot with no draft left writes one instead of saying so."""
import datetime as dt
import json

import pytest

from jarvis import daily_drafts as dd
from jarvis import publish_plan as pp
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, SkillError
from jarvis.skills import blog


def ctx(memory, **b):
    return SkillContext(config={"blog": dict(b)}, memory=memory, router=object())


def at(hour, minute=0):
    return dt.datetime.combine(dt.date.today(), dt.time(hour, minute))


@pytest.fixture
def news(monkeypatch, memory):
    """Trending stories, and a drafter that saves each one as a draft (like the real one)."""
    state = {"titles": [f"Story {i}" for i in range(40)], "unreadable": set(), "drafted": [], "topic_calls": 0}

    def topics(self, region="both", count=8, focus=""):
        state["topic_calls"] += 1
        done = {p["topic"] for p in personal(memory).blog_posts(limit=500)}
        return [{"title": t, "links": [], "domains": []} for t in state["titles"] if t not in done][:count]

    def draft(self, topic, source_urls=None, focus=""):
        if topic in state["unreadable"]:
            raise SkillError(f"couldn't read any source articles about '{topic}'")
        pid = personal(memory).add_blog_draft(topic=topic, title=topic, html="<p>x</p>", labels="[]", social="s",
                                               warnings="")
        state["drafted"].append(topic)
        return f'Draft #{pid} ready: "{topic}" (700 words)'
    monkeypatch.setattr(blog.BlogFindTopics, "topics", topics)
    monkeypatch.setattr(blog.BlogDraftPost, "run", draft)
    return state


def test_on_by_default_at_12_a_day():
    s = dd.settings({"blog": {}})
    assert s == {"on": True, "count": 12, "hours": "06:00-21:00"}
    assert dd.settings({"blog": {"daily_draft_time": "07:30"}})["hours"] == "07:30-21:00"     # the older setting


def test_spread_over_the_day():
    s = dd.settings({"blog": {}})
    assert dd.target_by(s, at(5, 59)) == 0
    assert dd.target_by(s, at(6, 0)) == 1                          # the first one as the day starts
    assert dd.target_by(s, at(13, 30)) == 7
    assert dd.target_by(s, at(21, 0)) == 12 and dd.target_by(s, at(23, 0)) == 12


def test_a_draft_is_written_when_the_day_is_behind(memory, news):
    c = ctx(memory)
    line = dd.tick(c, now=at(9, 0))
    assert line.startswith("Draft #") and news["drafted"] == ["Story 0"]
    assert dd.tick(c, now=at(9, 1)) is None                        # 2 minutes apart at least, even catching up
    assert dd.tick(c, now=at(9, 3)).startswith("Draft #")
    assert dd.made_today(memory, dt.date.today()) == 2


def test_a_late_start_catches_up_and_stops_at_the_days_number(memory, news):
    c, said = ctx(memory, drafts_per_day=4), []
    t = at(20, 0)
    for i in range(10):
        dd.tick(c, now=t + dt.timedelta(minutes=3 * i), say=said.append)
    assert len(news["drafted"]) == 4
    assert len(said) == 1 and "Today's 4 news drafts are written" in said[0]


def test_an_unreadable_story_is_skipped_for_the_next(memory, news):
    news["unreadable"] = {"Story 0", "Story 1"}
    assert dd.tick(ctx(memory), now=at(9)).startswith("Draft #")
    assert news["drafted"] == ["Story 2"]


def test_nothing_draftable_waits_and_says_so_once(memory, news):
    news["unreadable"] = set(news["titles"])
    c, said = ctx(memory), []
    assert dd.tick(c, now=at(9), say=said.append) is None
    assert dd.tick(c, now=at(9, 10), say=said.append) is None and news["topic_calls"] == 1   # waits 30 minutes
    dd.tick(c, now=at(9, 31), say=said.append)
    assert news["topic_calls"] == 2 and len(said) == 1 and "keep trying by myself" in said[0]


def test_paused_does_nothing(memory, news):
    assert dd.tick(ctx(memory, daily_drafts=False), now=at(9)) is None and news["topic_calls"] == 0


# ---- the order is saved when the user gives it ---------------------------------------------------------------------

def test_the_order_is_saved_for_real(memory, tmp_path):
    import yaml
    c = ctx(memory, daily_drafts=False, drafts_per_day=1)
    out = blog.BlogDailyDrafts(c).run(per_day=20, hours="07:00-20:00")
    assert out.startswith("Saved.") and "write 20 separate drafts" in out and "07:00-20:00" in out
    saved = yaml.safe_load((tmp_path / "personal-config.yaml").read_text())["blog"]    # kept after a restart
    assert saved["drafts_per_day"] == 20 and saved["daily_drafts"] is True and saved["daily_draft_hours"] == "07:00-20:00"
    assert dd.settings(c.config) == {"on": True, "count": 20, "hours": "07:00-20:00"}


def test_bad_hours_are_refused(memory):
    with pytest.raises(SkillError, match="07:00-22:00"):
        blog.BlogDailyDrafts(ctx(memory)).run(hours="whenever")


def test_tony_is_reminded_of_the_order_every_turn(memory):
    line = dd.prompt_line({"blog": {}}, memory)
    assert "blog_daily_drafts" in line and "draft 12 trending news stories" in line
    assert dd.prompt_line({"blog": {"daily_drafts": False}}, memory) == ""


def test_the_order_is_offered_when_the_user_says_it():
    import re
    said = "Fetch trending news every day, save it in the Blogger folder and sync 20 drafts to Blogger"
    assert re.search(blog.BlogDailyDrafts.triggers, said, re.I)


# ---- Blogger takes all of them; publishing never runs dry -----------------------------------------------------------

def test_blogger_takes_as_many_a_day_as_are_written(memory):
    assert blog.save_cap(ctx(memory, blogger_saves_per_day=12)) == 12               # 12 a day: Blogger's usual pace
    assert blog.save_cap(ctx(memory, blogger_saves_per_day=12, drafts_per_day=20)) == 20
    assert blog.save_cap(ctx(memory, blogger_saves_per_day=12, daily_drafts=False)) == 12
    assert blog.save_cap(ctx(memory, blogger_saves_per_day=25)) == 25


def test_twenty_drafts_go_into_blogger_in_a_day(memory, monkeypatch):
    now = [1_000_000.0]
    c = ctx(memory, blogger_saves_per_day=12, blogger_save_spacing_seconds=1200, drafts_per_day=20)
    memory.kv_set("blog:blogger_saves", json.dumps([now[0] - 1300 * i for i in range(1, 14)]))   # 13 sent today
    blog.pace_blogger_saves(c, now=lambda: now[0], sleep=lambda s: None)                        # the 14th may go


class App:
    def __init__(self, memory):
        self.memory, self.cfg, self.router = memory, {"blog": {}}, object()


def test_a_publishing_slot_with_no_draft_left_writes_one(memory, news):
    TZ = dt.timezone.utc
    now = dt.datetime(2026, 11, 12, 15, 0, tzinfo=TZ)
    pp.save_plan(memory, pp.make_plan(3, "ask", "now", now=now))
    said = []
    pp.run_slot(App(memory), said.append, [], now=now + dt.timedelta(minutes=1))
    assert news["drafted"] == ["Story 0"] and "no drafts waiting" not in said[0]
    assert "Next up is draft #" in said[0] and "Story 0" in said[0]


def test_publishing_with_none_left_tells_tony_to_write_one(memory):
    with pytest.raises(SkillError, match="write one now from today's trending news"):
        blog.BlogPublish(ctx(memory)).run(count=1)


def test_tony_runs_the_order_by_himself_while_he_runs(memory, news, monkeypatch):
    from jarvis.runtime import Runtime

    class RtApp:
        cfg, router = {"blog": {"daily_draft_hours": "00:00-23:59"}}, object()
    RtApp.memory = memory
    rt = Runtime(RtApp(), [])
    rt.say = lambda text, **k: None
    rt._start_daily_drafts(interval=3600)
    rt._daily_drafts_tick()
    assert news["drafted"] == ["Story 0"]
    rt.stop()
