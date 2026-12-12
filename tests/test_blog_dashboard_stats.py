"""'All-time, 30-day and 7-day totals are all 1,250; the system doesn't track today': Blogger's dashboard shows today,
yesterday, this month and top posts, so Tony reads it, and explains why the three totals are equal."""
import json

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.skills import SkillContext
from jarvis.skills import blog

PAGE = """Stats
Views today
87
Views yesterday
143
Views this month
1.2K
Views all time
1,250
Posts
Ghana's Influencer Economy  412
2025 in Review: The Scandals  301"""


class Edge:
    def __init__(self, text=PAGE, login=False):
        self.text, self.login, self.visited = text, login, []

    def goto(self, url):
        self.visited.append(url)
        return {"text": self.text, "structured": "", "login": self.login, "url": url}


def ctx(memory, llm_answer=None):
    router = Router({"utility": [ScriptedLLM([json.dumps(llm_answer or {})])]}) if llm_answer is not None else None
    return SkillContext(config={"blog": {"blogger_blog_id": "777"}}, memory=memory, router=router)


def test_the_stats_page_numbers_are_read(memory):
    e = Edge()
    d = blog.dashboard_stats(ctx(memory), browser=e)
    assert e.visited == ["https://www.blogger.com/blog/stats/week/777"]
    assert d["numbers"]["today"] == 87 and d["numbers"]["yesterday"] == 143
    assert d["numbers"]["this_month"] == 1200 and d["numbers"]["all_time"] == 1250


def test_the_ai_adds_the_top_posts(memory):
    d = blog.dashboard_stats(ctx(memory, {"today": 87, "top_posts": [{"title": "Ghana's Influencer Economy", "views": 412}]}),
                             browser=Edge())
    assert d["top_posts"] == [{"title": "Ghana's Influencer Economy", "views": 412}]


def test_signed_out_is_said_plainly(memory):
    d = blog.dashboard_stats(ctx(memory), browser=Edge(login=True))
    assert d["login"] is True and "aren't signed in to Google (Blogger) in my browser window" in d["why"]


def test_blog_stats_reports_today_and_explains_equal_totals(memory, monkeypatch):
    monkeypatch.setattr(blog, "dashboard_stats", lambda c, browser=None: {"numbers": {"today": 87, "yesterday": 143,
                                                                                       "all_time": 1250}, "top_posts": []})

    def api(c, method, path, **kw):
        if path == "/pageviews":
            return {"counts": [{"timeRange": "SEVEN_DAYS", "count": "1250"}, {"timeRange": "THIRTY_DAYS", "count": "1250"},
                               {"timeRange": "ALL_TIME", "count": "1250"}]}
        raise blog.SkillError("not in this test")
    monkeypatch.setattr(blog, "blogger_request", api)
    monkeypatch.setattr(blog, "blogger_live_posts", lambda c, since=None: (_ for _ in ()).throw(blog.SkillError("x")))
    monkeypatch.setattr(blog, "adsense_report", lambda c, r: (_ for _ in ()).throw(blog.SkillError("no adsense")))
    out = blog.BlogStats(ctx(memory)).run()
    assert "Blogger dashboard: today 87, yesterday 143, total 1,250" in out
    assert "every view Blogger has counted came in the last 7 days" in out


def test_the_rule_says_never_claim_a_figure_isnt_tracked():
    from jarvis.agent.prompts import topic_rules
    assert "never say a figure isn't" in " ".join(topic_rules({"blog_stats"}).split())


def test_every_layout_pairs_each_number_with_its_own_label():
    from jarvis.skills.blog import read_stat_numbers
    want = {"today": 87, "yesterday": 143, "all_time": 1250}
    assert read_stat_numbers("Views today\n87\nViews yesterday\n143\nViews all time\n1,250") == want   # number after
    assert read_stat_numbers("87\nViews today\n143\nViews yesterday\n1,250\nAll time") == want          # number before
    assert read_stat_numbers("Today: 87\nYesterday 143\nAll-time views 1,250") == want                  # same line



def test_the_users_own_blogger_wording():
    """Their page says 'Today Viewers', 'Yesterday Viewer', 'Total Viewers'."""
    from jarvis.skills.blog import read_stat_numbers
    want = {"today": 87, "yesterday": 143, "all_time": 1250}
    assert read_stat_numbers("Today Viewers\n87\nYesterday Viewer\n143\nTotal Viewers\n1,250") == want
    assert read_stat_numbers("87\nToday's viewers\n143\nYesterday viewer\n1,250\nTotal") == want
    got = read_stat_numbers("Today Viewers 87\nYesterday Viewer 143\nTotal Viewers 1,250\nTotal posts 40")
    assert got == want                                    # 'Total posts' isn't mistaken for viewers


class SlowEdge(Edge):
    """The Stats page draws its numbers a moment after it opens."""
    def __init__(self, later):
        super().__init__(text="Stats\nLoading...")
        self.later, self.reads = later, 0

    def read(self):
        self.reads += 1
        return {"text": self.later, "structured": "", "login": False}


def test_numbers_drawn_after_the_page_opens_are_read_on_a_second_look(memory):
    e = SlowEdge(PAGE)
    d = blog.dashboard_stats(ctx(memory), browser=e)
    assert e.reads == 1 and d["numbers"]["today"] == 87


def test_a_page_with_no_numbers_says_so_instead_of_nothing(memory):
    d = blog.dashboard_stats(ctx(memory), browser=SlowEdge("Stats\nSomething went wrong"))
    assert "couldn't find any view numbers" in d["error"]


def test_a_page_with_today_is_read_once(memory):
    e = SlowEdge("unused")
    e.text = PAGE
    blog.dashboard_stats(ctx(memory), browser=e)
    assert e.reads == 0
