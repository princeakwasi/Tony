"""The user couldn't make a new static page on Blogger in Tony's Edge window. Two faults in Tony's New-post guard:

1. Pages aren't posts, but the guard looked every editor up under /posts/. Blogger says 'not found' for a page's number
   there, and 'not found' meant 'a brand-new empty post', so ANY page editor Tony's browser touched (opening it, a click
   on Publish, a tab Edge restored) was taken away. Now a page is looked up as a page, left alone unless it's a
   brand-new empty one Tony landed on by himself, and never deleted.
2. A click in a tab that was ALREADY in an editor (the user's own New post / New page, which they asked Tony to help
   with) counted as opening it, so Tony took the tab off it and deleted the user's fresh draft. Now that click is
   left alone."""
import datetime as dt
import re

import pytest

from jarvis import blogger_map as bm
from jarvis.integrations import browser as br
from jarvis.skills import SkillContext
from jarvis.skills import blog as blog_mod
from jarvis.skills.base import SkillError
from jarvis.skills.blog_pages import BlogPages
from jarvis.skills.browser_skills import BrowserClick

BID = "123456"
PAGES = f"https://www.blogger.com/blog/pages/{BID}"                  # the blog's Pages list
POSTS = f"https://www.blogger.com/blog/posts/{BID}"
ABOUT = f"https://www.blogger.com/blog/page/edit/{BID}/456"          # an existing page (About Us)
NEW_PAGE = f"https://www.blogger.com/blog/page/edit/{BID}/888"       # the empty page New page saved seconds ago
NEW_PAGE_NO_ID = f"https://www.blogger.com/blog/page/edit/{BID}"     # New page before it has its number
UNKNOWN_PAGE = f"https://www.blogger.com/blog/page/edit/{BID}/321"   # a page the API can't show
FRESH_POST = f"https://www.blogger.com/blog/post/edit/{BID}/999"     # the empty post New post saved seconds ago


def now_iso(minutes_ago=0):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)).isoformat()


class Page:
    """A tab in Tony's Edge window."""
    def __init__(self, url="about:blank"):
        self.url, self.history, self.backs = url, [], 0
        self.context = self

    def new_cdp_session(self, page):
        raise RuntimeError("no CDP")                    # tab ids can't be read: found by address instead

    def title(self):
        return "Blogger"

    def bring_to_front(self):
        pass

    def inner_text(self, sel):
        return "text"

    def goto(self, url, **k):
        self.history.append(self.url)
        self.url = url

    def go_back(self, **k):
        self.backs += 1
        if self.history:
            self.url = self.history.pop()

    def is_closed(self):
        return False

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js):
        return 0


class Ctx:
    def __init__(self, *urls):
        self.pages = [Page(u) for u in urls]

    def new_page(self):
        self.pages.append(Page())
        return self.pages[-1]


class Api:
    """Blogger's API. Posts and pages are separate: /posts/<a page's number> is 404, like the real thing."""
    def __init__(self):
        self.items = {
            "posts": {"999": {"id": "999", "title": "", "content": "", "status": "DRAFT", "updated": now_iso()}},
            "pages": {"456": {"id": "456", "title": "About Us", "content": "<p>Story Hub is...</p>", "status": "LIVE",
                              "updated": now_iso(60 * 24)},
                      "888": {"id": "888", "title": "", "content": "", "status": "DRAFT", "updated": now_iso()}}}
        self.calls = []

    def __call__(self, ctx, method, path, **kw):
        self.calls.append((method, path))
        kind, _, pid = path.strip("/").partition("/")
        store = self.items.get(kind, {})
        if method == "GET":
            if pid not in store:
                raise SkillError("Blogger said 404 Not Found")
            return store[pid]
        if method == "DELETE":
            store.pop(pid, None)
        return {}

    @property
    def deleted(self):
        return [p for m, p in self.calls if m == "DELETE"]


@pytest.fixture
def ctx(memory, tmp_path):
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    c.user_text = ""
    yield c
    c.user_text = ""


@pytest.fixture
def api(monkeypatch):
    a = Api()
    monkeypatch.setattr(blog_mod, "blogger_request", a)
    return a


def edge(ctx, *urls):
    tabs = Ctx(*(urls or ("https://mail.google.com/",)))
    b = br.Browser("/tmp/x", mode="edge", page=tabs.pages[-1], run=lambda f: f())
    b._fake_ctx = tabs
    b.guard = br.landing_guard(ctx)
    ctx._browser = b
    return b, tabs


def stays(monkeypatch):
    """A click that doesn't change the address (a button inside the editor: Publish, the title box...)."""
    monkeypatch.setattr(br, "op_click", lambda p, target: {"url": p.url, "title": "Edit page"})


# ---- 1. a page's editor is judged as a page ----
def test_opening_an_existing_pages_editor_is_left_alone(ctx, api):
    b, tabs = edge(ctx)
    r = b.goto(ABOUT)
    assert "left_editor" not in r and tabs.pages[-1].url == ABOUT
    assert ("GET", "/pages/456") in api.calls
    assert not any(p.startswith("/posts/") for _, p in api.calls)      # never looked up as a post again


def test_a_page_blogger_cant_show_is_never_taken_away(ctx, api):
    b, tabs = edge(ctx)
    r = b.goto(UNKNOWN_PAGE)
    assert "left_editor" not in r and tabs.pages[-1].url == UNKNOWN_PAGE and api.deleted == []


def test_tonys_own_misclick_on_new_page_is_undone_but_no_page_is_ever_deleted(ctx, api, monkeypatch):
    b, tabs = edge(ctx)
    b.goto(PAGES)
    tab = tabs.pages[-1]
    monkeypatch.setattr(br, "op_click", lambda p, target: (p.goto(NEW_PAGE), {"url": p.url})[1])
    r = b.click("New page")
    assert "New page editor" in r["left_editor"] and "didn't delete anything" in r["left_editor"]
    assert tab.url == PAGES and api.deleted == []
    assert not any(p.startswith("/posts/") for _, p in api.calls)


def test_when_the_user_says_click_new_page_tony_stays_in_it(ctx, api, monkeypatch):
    b, tabs = edge(ctx)
    b.goto(PAGES)
    ctx.user_text = "click New page"
    monkeypatch.setattr(br, "op_click", lambda p, target: (p.goto(NEW_PAGE), {"url": p.url})[1])
    r = b.click("New page")
    assert "left_editor" not in r and tabs.pages[-1].url == NEW_PAGE and api.deleted == []


def test_restored_page_editors_keep_real_pages(ctx, api):
    about, empty, gmail = Page(ABOUT), Page(NEW_PAGE), Page("https://mail.google.com/")
    tabs = Ctx()
    tabs.pages = [gmail, about, empty]
    b = br.Browser("/tmp/x", mode="edge", page=gmail, run=lambda f: f())
    b._fake_ctx = tabs
    b.guard = br.landing_guard(ctx)
    b._restored = [("", ABOUT), ("", NEW_PAGE)]
    b._settle_restored()
    assert about.url == ABOUT                                          # the user's real page stays open in its editor
    assert empty.url == "about:blank"                                  # a page New page saved seconds ago: blanked
    assert api.deleted == [] and gmail.url == "https://mail.google.com/"


# ---- 2. a click in a tab that was already in the editor didn't open it ----
def test_a_click_on_publish_in_the_users_own_new_page_keeps_it(ctx, api, monkeypatch):
    b, tabs = edge(ctx, NEW_PAGE)                                      # the user opened New page themselves
    stays(monkeypatch)
    r = b.click("Publish")
    assert "left_editor" not in r and tabs.pages[-1].url == NEW_PAGE and tabs.pages[-1].backs == 0
    assert api.calls == []


def test_a_click_in_the_users_own_new_post_keeps_their_draft(ctx, api, monkeypatch):
    b, tabs = edge(ctx, FRESH_POST)                                    # the user opened New post themselves
    stays(monkeypatch)
    out = BrowserClick(ctx).run(target="Title")                       # the skill's own second check too
    assert out.startswith("Clicked 'Title'")
    assert tabs.pages[-1].url == FRESH_POST and api.deleted == []


def test_a_new_editor_that_gets_its_number_during_the_click_is_the_same_editor(ctx, api, monkeypatch):
    b, tabs = edge(ctx, NEW_PAGE_NO_ID)
    monkeypatch.setattr(br, "op_click", lambda p, target: (setattr(p, "url", NEW_PAGE), {"url": p.url})[1])
    r = b.click("Title")
    assert "left_editor" not in r and tabs.pages[-1].url == NEW_PAGE and api.calls == []


def test_a_click_from_the_dashboard_into_new_post_is_still_undone(ctx, api, monkeypatch):
    b, tabs = edge(ctx, POSTS)
    monkeypatch.setattr(br, "op_click", lambda p, target: (p.goto(FRESH_POST), {"url": p.url})[1])
    r = b.click("7")
    assert r["left_editor"] and api.deleted == ["/posts/999"] and tabs.pages[-1].url == POSTS


@pytest.mark.parametrize("before,after,same", [
    (NEW_PAGE, NEW_PAGE, True),
    (NEW_PAGE + "?hl=en", NEW_PAGE + "#x", True),
    (NEW_PAGE_NO_ID, NEW_PAGE, True),
    (FRESH_POST, FRESH_POST, True),
    (ABOUT, NEW_PAGE, False),                                          # a different page's editor
    (PAGES, NEW_PAGE, False),                                          # from the dashboard: the click opened it
    ("", NEW_PAGE, False),
    ("https://example.com/a", "https://example.com/a", False),
])
def test_same_editor(before, after, same):
    assert bm.same_editor(before, after) is same


# ---- 3. "make a new page on my blog" goes to the API skill, not the button ----
@pytest.mark.parametrize("text", ["create a new page on my blog", "add a new page to my website",
                                  "on Blogger make a new page called FAQ"])
def test_new_page_requests_on_the_blog_offer_blog_pages(text):
    assert re.search(BlogPages.triggers, text, re.I)


@pytest.mark.parametrize("text", ["open a new page", "open a new tab", "create a new page in Word"])
def test_other_new_page_requests_dont(text):
    assert not re.search(BlogPages.triggers, text, re.I)


def test_the_refusal_points_tony_at_blog_pages():
    assert "blog_pages" in bm.NO_CREATE
