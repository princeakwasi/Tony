"""'Give the full update on all the Blogger tabs' = every SECTION of the Blogger dashboard, read and reported; not a
list of open browser tabs. Tony's own tabs are reused, and leftovers are cleaned up with approval."""
import json
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM
from jarvis import channels, repair
from jarvis.agent import Agent
from jarvis.integrations import browser as br
from jarvis.llm.embed import Embedder
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry, blogger_site
from jarvis.skills.blogger_site import BloggerReport, grounded

BID = "123456"
ASK = "Give the full update on all the blogger Tabs"
TEXT = {"posts": "All (40) Drafts (5) Published (35)", "stats": "Today 12 Yesterday 30 All time 1,250",
        "comments": "No comments awaiting moderation", "earnings": "Your site is being reviewed by AdSense"}


class FakeBrowser:
    def __init__(self):
        self.opened = []

    def open_in_tab(self, url, reuse="", front=True, wait_ms=0):
        self.opened.append(url)
        sec = url.split("/blog/")[1].split("/")[0]
        self.cur = {"url": url, "title": sec.title(), "text": TEXT.get(sec, f"{sec} options"), "elements": []}
        return self.cur

    def read(self):
        return self.cur

    def screenshot(self, path):
        open(path, "wb").write(b"PNG")


@pytest.fixture
def ctx(memory, tmp_path, monkeypatch):
    monkeypatch.setattr(blogger_site, "_sleep", lambda s: None)
    monkeypatch.setattr(channels, "send_file", lambda p, c="": "Telegram")
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    c._browser = FakeBrowser()
    return c


def test_every_section_is_opened_and_reported_from_the_page(ctx):
    out = BloggerReport(ctx).run()
    opened = [u.split("/blog/")[1].split("/")[0] for u in ctx._browser.opened]
    assert opened == ["posts", "stats", "comments", "pages", "layout", "themes", "settings"]   # earnings -> adsense_earnings
    assert "• Posts: All (40) Drafts (5) Published (35)" in out and "• Comments:" in out
    assert "• Earnings" not in out                                   # earnings isn't a report section any more
    assert "1,250" in out and "section by section" in out


def test_a_summary_with_a_number_that_is_not_on_the_page_is_thrown_away(ctx):
    made_up = {"posts": "You have 40 posts: 35 published and 5 drafts.", "stats": "You had 9,999 views today.",
               "comments": "Nothing is waiting for you."}
    ctx.router = Router({"chat": [ScriptedLLM([])], "utility": [ScriptedLLM([json.dumps(made_up)])]})
    out = BloggerReport(ctx).run(only=["posts", "stats", "comments"])
    assert "You have 40 posts: 35 published and 5 drafts." in out            # every number is on the page: kept
    assert "9,999" not in out and "1,250" in out                              # invented: replaced by the page's own
    assert grounded("12 today", "Today 12") and not grounded("13 today", "Today 12")


def test_the_users_exact_words_reach_the_report_not_the_browser_tabs(memory, embedder, tmp_path, monkeypatch):
    monkeypatch.setattr(blogger_site, "_sleep", lambda s: None)
    llm = ScriptedLLM([])                                                       # no model is needed at all
    router = Router({"chat": [llm]})
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory, router=router)
    c._browser = FakeBrowser()
    reg = SkillRegistry.discover(c, embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    out = agent.run(ASK)
    assert "section by section" in out and "• Stats:" in out and "[[" not in out and llm.calls == []
    names = [s.name for s in reg.select(ASK, 6)]
    assert "blogger_report" in names and "browser_tabs" not in names and "browser_switch_tab" not in names
    assert "browser_tabs" in [s.name for s in reg.select("which tabs are open in the browser", 6)]


# ---- Tony's own tabs: reused; leftovers closed only with approval ------------------------------------------------

class Page:
    def __init__(self, url, title="t"):
        self.url, self._t, self.closed = url, title, False

    def title(self):
        return self._t

    def bring_to_front(self):
        pass

    def inner_text(self, sel):
        return "text"

    def goto(self, url, **k):
        self.url = url

    def is_closed(self):
        return self.closed


class Ctx:
    def __init__(self, *pages):
        self.pages = list(pages)

    def new_page(self):
        self.pages.append(Page("about:blank"))
        return self.pages[-1]


def edge(*pages):
    c = Ctx(*pages)
    for p in c.pages:
        p.close = lambda p=p: (setattr(p, "closed", True), c.pages.remove(p))
    b = br.Browser("/tmp/x", mode="edge", page=c.pages[0], run=lambda f: f())
    b._fake_ctx = c
    return b, c


def test_going_to_pages_reuses_tonys_tab_instead_of_piling_up(tmp_path):
    b, c = edge(Page("https://mail.google.com/", "Gmail"))
    for u in ("https://a.example/", "https://b.example/", "https://c.example/"):
        b.goto(u)
    assert len(c.pages) == 2 and c.pages[0].url == "https://mail.google.com/" and c.pages[1].url == "https://c.example/"
    b.goto("https://d.example/", new_tab="new")
    assert len(c.pages) == 3


def test_leftover_editor_tabs_are_found_and_closed_only_by_the_fix(memory, monkeypatch):
    ed = lambda n: Page(f"https://www.blogger.com/blog/post/edit/{BID}/{n}", "Post: Edit")
    b, c = edge(Page("https://mail.google.com/", "Gmail"), ed(1), ed(2), ed(3),
                Page(f"https://www.blogger.com/blog/stats/week/{BID}", "Stats"))
    monkeypatch.setattr(br, "debug_port_up", lambda port: True)
    monkeypatch.setattr(br, "get_browser", lambda ctx: b)
    app = SimpleNamespace(cfg={"browser": {"mode": "edge"}})
    [p] = repair._leftover_tabs(app, SkillContext(config=app.cfg, memory=memory))
    assert "3 Blogger post-editor tabs" in p.what and len(c.pages) == 5          # finding closes nothing
    res = repair.fix([p])
    assert res[0]["ok"] and [x._t for x in c.pages] == ["Gmail", "Stats"]


def test_empty_untitled_drafts_are_deleted_but_real_ones_never(memory, monkeypatch):
    items = [{"id": "1", "title": "", "content": "<p><br></p>"}, {"id": "2", "title": "My story", "content": ""},
             {"id": "3", "title": "(Untitled)", "content": "A first line"}]
    deleted = []

    def api(ctx, method, path, **kw):
        if method == "DELETE":
            deleted.append(path)
            items[:] = [i for i in items if f"/posts/{i['id']}" != path]
            return {}
        return {"items": list(items)}
    monkeypatch.setattr("jarvis.skills.blog.blogger_request", api)
    ctx = SkillContext(config={"blog": {"blogger_blog_id": BID}}, memory=memory)
    [p] = repair._empty_drafts(SimpleNamespace(cfg=ctx.config), ctx)
    assert "1 empty, untitled draft" in p.what
    assert repair.fix([p])[0]["ok"] and deleted == ["/posts/1"]
