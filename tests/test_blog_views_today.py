"""'How many viewers do we have today?': Blogger's API has no 'today' and the stats page needs Tony's Edge window,
so he counts it himself from Blogger's all-time total."""
import datetime as dt
import time

import pytest

from conftest import ScriptedLLM
from jarvis import blog_views
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills import blog


after_midnight = pytest.mark.skipif(dt.datetime.now().time() < dt.time(0, 30),
                                    reason="uses a reading at 00:05 today, which hasn't happened yet")


@pytest.fixture
def ctx(memory, tmp_path):
    return SkillContext(memory=memory, config={"blog": {"blogger_blog_id": "123"}})


def at(hour, minute=0, days_ago=0):
    d = dt.date.today() - dt.timedelta(days=days_ago)
    return dt.datetime.combine(d, dt.time(hour, minute)).timestamp()


def blogger_total(monkeypatch, totals):
    """Blogger answers with the next all-time total each time it's asked."""
    seq = list(totals)

    def fake(ctx, method, path, **kw):
        assert path == "/pageviews"
        return {"counts": [{"timeRange": "ALL_TIME", "count": str(seq.pop(0) if len(seq) > 1 else seq[0])}]}
    monkeypatch.setattr(blog, "blogger_request", fake)


def test_counted_from_the_total_at_midnight(memory):
    blog_views.record(memory, 1000, at(22, 30, days_ago=2))
    blog_views.record(memory, 1100, at(0, 10, days_ago=1))       # yesterday started at about 1,100
    blog_views.record(memory, 1180, at(0, 5))                    # today started at about 1,180
    blog_views.record(memory, 1200, at(9))
    rs = blog_views.readings(memory)
    t = blog_views.today(rs, 1217, now=at(12))
    assert t["exact"] and t["count"] == 37
    assert blog_views.yesterday(rs, now=at(12)) == 80
    assert blog_views.say_today(t, 1217) == "Today so far: 37 views."


def test_not_running_at_midnight_says_since_when(memory):
    blog_views.record(memory, 500, at(21, 40, days_ago=1))
    t = blog_views.today(blog_views.readings(memory), 552, now=at(8))
    assert not t["exact"] and t["from_yesterday"] and t["count"] == 52
    assert "Since 21:40 yesterday: 52 views" in blog_views.say_today(t, 552) and "yesterday evening" in \
        blog_views.say_today(t, 552)
    blog_views.record(memory, 560, at(9, 14))
    t = blog_views.today(blog_views.readings(memory), 571, now=at(10))
    assert not t["from_yesterday"] and t["count"] == 11 and "Since 09:14 today" in blog_views.say_today(t, 571)


def test_first_ever_reading_says_counting_has_just_started(memory):
    assert blog_views.today([], 900) is None
    assert "just started counting" in blog_views.say_today(None, 900)


def test_readings_are_kept_small_and_old_ones_dropped(memory):
    now = time.time()
    blog_views.record(memory, 1, now - 20 * 86400)
    blog_views.record(memory, 2, now)
    blog_views.record(memory, 2, now + 5)                        # the same total a moment later: not stored twice
    assert [n for _, n in blog_views.readings(memory)] == [2]


def no_browser(c):
    raise AssertionError("the Stats page shouldn't be opened when today's count is exact")


@after_midnight
def test_the_quick_skill_answers_and_notes_the_reading(ctx, monkeypatch):
    blog_views.record(ctx.memory, 1180, at(0, 5))
    blogger_total(monkeypatch, [1217])
    monkeypatch.setattr(blog, "dashboard_stats", no_browser)         # counted since midnight: no browser needed
    out = blog.BlogViewsToday(ctx).run()
    assert out == ("Today so far: 37 views (counted from Blogger's own total since midnight). All time: 1,217. "
                   "(Blogger counts page views, not separate people.)")
    assert blog_views.readings(ctx.memory)[-1][1] == 1217


def test_not_counting_since_midnight_the_page_is_tried_and_its_problem_said_briefly(ctx, monkeypatch):
    noon = dt.datetime.combine(dt.date.today(), dt.time(12, 0)).timestamp()
    monkeypatch.setattr(time, "time", lambda: noon)
    blog_views.record(ctx.memory, 1180, at(7))
    blogger_total(monkeypatch, [1217])
    # what's left after Tony tried to sign in himself is passed on as it is
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"login": True, "why": "Google is still waiting for you to "
                                                                                 "approve on your phone (tap 47)"})
    out = blog.BlogViewsToday(ctx).run()
    assert out.startswith("Since 07:00 today: 37 views.")                       # the count comes first
    assert ("I couldn't read your Blogger Stats page: Google is still waiting for you to approve on your phone "
            "(tap 47).)") in out
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"login": True})
    assert "my browser window isn't signed in to Blogger" in blog.BlogViewsToday(ctx).run()


def test_without_a_midnight_count_the_stats_page_number_comes_first(ctx, monkeypatch):
    import datetime as dt
    import time
    noon = dt.datetime.combine(dt.date.today(), dt.time(12, 0)).timestamp()
    monkeypatch.setattr(time, "time", lambda: noon)      # just after midnight the first reading IS today's start
    blogger_total(monkeypatch, [900])
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"numbers": {"today": 41, "yesterday": 77, "all_time": 905}})
    assert blog.BlogViewsToday(ctx).run().startswith(
        "Today so far: 41 views (from your Blogger Stats page). Yesterday: 77. All time: 905.")
    assert blog_views.readings(ctx.memory)[-1][1] == 900                       # the count still goes on
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"error": "the page didn't load"})
    out = blog.BlogViewsToday(ctx).run()
    assert "I couldn't read your Blogger Stats page: the page didn't load." in out and "just started counting" in out


def test_stats_page_works_even_when_the_api_does_not(ctx, monkeypatch):
    def down(*a, **k):
        raise SkillError("Google sign-in expired")
    monkeypatch.setattr(blog, "blogger_request", down)
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"numbers": {"today": 12}})
    assert blog.BlogViewsToday(ctx).run().startswith("Today so far: 12 views (from your Blogger Stats page).")


def test_blogger_unreachable_is_said(ctx, monkeypatch):
    def down(*a, **k):
        raise SkillError("Google sign-in expired")
    monkeypatch.setattr(blog, "blogger_request", down)
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"login": True})
    with pytest.raises(SkillError, match="sign-in expired"):
        blog.BlogViewsToday(ctx).run()
    assert blog_views.note(ctx) is None


@after_midnight
def test_the_question_is_answered_directly_without_the_model(memory, embedder, monkeypatch):
    blog_views.record(memory, 1180, at(0, 5))
    blogger_total(monkeypatch, [1217])
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"numbers": {"today": 37}})
    llm = ScriptedLLM(["should not be called"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={"blog": {"blogger_blog_id": "123"}}, memory=memory,
                                              router=router), embedder)
    agent = Agent(router, reg, memory, lambda d: True, learn=False)
    out = agent.run("How many viewers do we have today")
    assert out.startswith("Today so far: 37 views (counted from Blogger's own total since midnight).")
    assert llm.calls == []
    agent.wait_background(5)


def test_only_view_questions_about_today_are_taken():
    import re
    pat = blog.BlogViewsToday.direct
    for q in ("How many viewers do we have today", "how many views today?", "what's our traffic today",
              "any visitors so far?"):
        assert re.search(pat, q, re.I), q
    for q in ("Write a post about getting more viewers today", "how many views did my youtube video get today",
              "how many viewers yesterday", "post the news today"):
        assert not re.search(pat, q, re.I), q


@after_midnight
def test_blog_stats_includes_the_counted_number(ctx, monkeypatch):
    blog_views.record(ctx.memory, 1180, at(0, 5))
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"error": "page didn't load"})

    def fake(c, method, path, **kw):
        if path == "/pageviews":
            return {"counts": [{"timeRange": "SEVEN_DAYS", "count": "300"}, {"timeRange": "THIRTY_DAYS", "count": "900"},
                               {"timeRange": "ALL_TIME", "count": "1217"}]}
        return {}
    monkeypatch.setattr(blog, "blogger_request", fake)
    monkeypatch.setattr(blog, "blogger_live_posts", lambda c, **k: [])
    monkeypatch.setattr(blog, "adsense_report", lambda c, r: (_ for _ in ()).throw(SkillError("not set up")))
    out = blog.BlogStats(ctx).run()
    assert out.splitlines()[0] == "Counted by me from Blogger's total: Today so far: 37 views."


def test_the_counter_notes_just_after_midnight():
    c = blog_views.Counter(lambda: None, every=1200)
    assert 30 <= c._wait() <= 1200
