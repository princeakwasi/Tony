"""'Today so far: 0 views (from your Blogger Stats page). Yesterday: 0. All time: 12,625.' wasn't true. When the stats
page's own labels weren't found, an AI read the page and its JSON had "today"/"yesterday" filled in with numbers the page
never showed (0). Now an AI's number counts only if the page shows it next to its label, a 0 gets a second look, and the
answer is checked against Tony's own count from Blogger's all-time total."""
import datetime as dt
import json
import time

import pytest

from conftest import ScriptedLLM
from jarvis import blog_views
from jarvis.llm.router import Router
from jarvis.skills import SkillContext
from jarvis.skills import blog

PAGE = "Stats\nViews today\n87\nViews yesterday\n143\nViews all time\n12,625"


class Edge:
    def __init__(self, text, later=None):
        self.text, self.later, self.reads = text, later, 0

    def goto(self, url):
        return {"text": self.text, "structured": "", "login": False, "url": url}

    def read(self):
        self.reads += 1
        return {"text": self.later if self.later is not None else self.text, "structured": "", "login": False,
                "url": "https://www.blogger.com/blog/stats/week/777"}


def ctx(memory, llm_answer=None):
    router = Router({"utility": [ScriptedLLM([json.dumps(llm_answer)] * 3)]}) if llm_answer is not None else None
    return SkillContext(config={"blog": {"blogger_blog_id": "777"}}, memory=memory, router=router)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(blog, "_stats_pause", lambda s: None)


def test_numbers_an_ai_made_up_are_not_taken_as_the_page(memory):
    page = "Stats\nOverview\nLast 7 days\nPosts\nGhana's Influencer Economy"      # its numbers not drawn yet
    made_up = {"today": 0, "yesterday": 0, "all_time": 0, "top_posts": []}
    d = blog.dashboard_stats(ctx(memory, made_up), browser=Edge(page))
    assert "numbers" not in d and "couldn't find any view numbers" in d["error"]


def test_an_ai_number_the_page_really_shows_is_kept(memory):
    page = "Stats overview: so far your blog has had 87 views today, and 12,625 in total since it started."
    d = blog.dashboard_stats(ctx(memory, {"today": 87, "all_time": 12625, "yesterday": 140}), browser=Edge(page))
    assert d["numbers"] == {"today": 87, "all_time": 12625}                      # 140 isn't on the page


def test_a_zero_gets_a_second_look(memory):
    e = Edge("Stats\nViews today\n0\nViews yesterday\n0\nViews all time\n12,625", later=PAGE)
    d = blog.dashboard_stats(ctx(memory), browser=e)
    assert e.reads == 1 and d["numbers"]["today"] == 87 and d["numbers"]["yesterday"] == 143


@pytest.mark.parametrize("page", ["Today\nViewers\n87\nYesterday\nViewers\n143\nTotal\nViewers\n12,625",
                                  "87 Today viewers\n143 Yesterday viewers\n12,625 Total viewers",
                                  "87\nToday\nViewers\n143\nYesterday\nViewers\n12,625\nTotal"])
def test_more_layouts_of_the_stats_cards(page):
    assert blog.read_stat_numbers(page) == {"today": 87, "yesterday": 143, "all_time": 12625}


# ---- the answer, checked against Blogger's total -------------------------------------------------------------------

@pytest.fixture
def noon(monkeypatch):
    t = dt.datetime.combine(dt.date.today(), dt.time(12, 0)).timestamp()
    monkeypatch.setattr(time, "time", lambda: t)
    return t


def at(hour, minute=0, days_ago=0):
    return dt.datetime.combine(dt.date.today() - dt.timedelta(days=days_ago), dt.time(hour, minute)).timestamp()


def blogger_total(monkeypatch, total):
    monkeypatch.setattr(blog, "blogger_request",
                        lambda c, m, p, **k: {"counts": [{"timeRange": "ALL_TIME", "count": str(total)}]})


def views_ctx(memory):
    return SkillContext(memory=memory, config={"blog": {"blogger_blog_id": "777"}})


def test_a_page_showing_fewer_than_the_total_grew_is_not_believed(memory, monkeypatch, noon):
    blog_views.record(memory, 12540, at(0, 5, days_ago=1))
    blog_views.record(memory, 12600, at(0, 5))
    blogger_total(monkeypatch, 12625)
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"numbers": {"today": 0, "yesterday": 0, "all_time": 12625}})
    out = blog.BlogViewsToday(views_ctx(memory)).run()
    assert out.startswith("Today so far: 25 views, counted from Blogger's own total (since midnight). Your Blogger "
                          "Stats page showed 0 for today, which is lower than that, so I'm going by the total.")
    assert "Yesterday: 60 (counted from Blogger's total; the Stats page showed 0)." in out
    assert "All time: 12,625." in out


def test_the_page_is_used_when_it_agrees_or_shows_more(memory, monkeypatch, noon):
    blog_views.record(memory, 12600, at(0, 5))
    blogger_total(monkeypatch, 12625)
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"numbers": {"today": 31, "yesterday": 70}})
    out = blog.BlogViewsToday(views_ctx(memory)).run()
    assert out.startswith("Today so far: 31 views (from your Blogger Stats page). Yesterday: 70. All time: 12,625.")


def test_zeros_that_cant_be_checked_yet_are_said_to_be_unchecked(memory, monkeypatch, noon):
    blogger_total(monkeypatch, 12625)                      # Tony only just started counting: nothing to compare
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {"numbers": {"today": 0, "yesterday": 0}})
    out = blog.BlogViewsToday(views_ctx(memory)).run()
    assert out.startswith("Today so far: 0 views (from your Blogger Stats page). Yesterday: 0.")
    assert "haven't been counting from Blogger's total long enough to double-check" in out
