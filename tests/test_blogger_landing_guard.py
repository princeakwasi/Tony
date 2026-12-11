"""Empty untitled Blogger drafts kept appearing after the click-level fix (eed0432): that fix only guarded the tools the
MODEL calls, but background work drives the browser directly. Above all a page watch saved before earnings moved to
AdSense still held Blogger's /earnings/ address, which redirects into the New post editor, so every few hours a check
made another empty draft. Now the guard sits in the Browser itself (every address, background look and click), old
watches are mended to AdSense, and a watch never opens an editor address."""
import datetime as dt
import threading

import pytest

from jarvis import watchers
from jarvis.integrations import browser as br
from jarvis.skills import SkillContext
from jarvis.skills import blog as blog_mod
from jarvis.skills.base import SkillError
from jarvis.skills.browser_skills import BrowseWeb

BID = "123456"
EARNINGS = f"https://www.blogger.com/blog/earnings/{BID}"
POSTS = f"https://www.blogger.com/blog/posts/{BID}"
STATS = f"https://www.blogger.com/blog/stats/week/{BID}"
NEW = f"https://www.blogger.com/blog/post/edit/{BID}/999"          # where the earnings address redirects
OLD = f"https://www.blogger.com/blog/post/edit/{BID}/777"          # an existing post's editor
CREATE = f"https://www.blogger.com/blog/post/create/{BID}"          # a new editor before it has a post number


def now_iso(minutes_ago=0):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)).isoformat()


class Page:
    """A tab in Tony's Edge window. Blogger's earnings address redirects to a brand-new post editor."""
    def __init__(self, url="about:blank"):
        self.url, self.history, self.front = url, [], False

    def title(self):
        return "Edit post" if "/post/" in self.url else "Blogger"

    def bring_to_front(self):
        self.front = True

    def inner_text(self, sel):
        return "text"

    def goto(self, url, **k):
        self.history.append(self.url)
        self.url = NEW if "/earnings/" in url else url

    def go_back(self, **k):
        if self.history:
            self.url = self.history.pop()

    def is_closed(self):
        return False

    def wait_for_timeout(self, ms):
        pass


class Ctx:
    def __init__(self, *urls):
        self.pages = [Page(u) for u in urls]

    def new_page(self):
        self.pages.append(Page())
        return self.pages[-1]


class Api:
    """Blogger's API: GET a post, DELETE a post."""
    def __init__(self, posts=None):
        self.posts = posts if posts is not None else {"999": {"id": "999", "title": "", "content": "",
                                                              "status": "DRAFT", "updated": now_iso()}}
        self.calls = []

    def __call__(self, ctx, method, path, **kw):
        self.calls.append((method, path))
        pid = path.rsplit("/", 1)[-1]
        if method == "GET":
            if pid not in self.posts:
                raise SkillError("Blogger said 404 Not Found")
            return self.posts[pid]
        if method == "DELETE":
            self.posts.pop(pid, None)
            return {}
        return {}

    @property
    def deleted(self):
        return [p for m, p in self.calls if m == "DELETE"]


@pytest.fixture
def ctx(memory, tmp_path):
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    c.user_text = ""                                 # the user's message lives in a context variable: start clean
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


# ---- the browser's own guard: every address, background look and click ----
def test_an_address_that_redirects_into_the_editor_is_left_and_its_draft_deleted(ctx, api):
    b, tabs = edge(ctx)
    r = b.goto(EARNINGS)
    assert "went straight back and deleted the empty draft" in r["left_editor"]
    assert api.deleted == ["/posts/999"]
    assert not any("/post/" in p.url for p in tabs.pages)              # no editor tab left open
    assert len(tabs.pages) == 2                                         # nothing closed: Tony's tab is just blank now


def test_a_background_look_from_a_scheduled_job_is_guarded_too(ctx, api):
    b, tabs = edge(ctx, "https://mail.google.com/", POSTS)
    before = b._page
    out = {}
    t = threading.Thread(target=lambda: out.update(b.open_in_tab(EARNINGS, reuse=EARNINGS, front=False)))
    t.start()
    t.join()                                                           # no user message at all in that thread
    assert out["left_editor"] and api.deleted == ["/posts/999"]
    assert b._page is before and not any("/post/" in p.url for p in tabs.pages)


def test_a_click_that_lands_in_a_new_editor_goes_back_to_the_page_it_came_from(ctx, api, monkeypatch):
    b, tabs = edge(ctx)
    b.goto(POSTS)
    page = tabs.pages[-1]
    monkeypatch.setattr(br, "op_click", lambda p, target: (p.goto(NEW), {"url": p.url, "title": "Edit post"})[1])
    r = b.click("7")
    assert r["left_editor"].startswith("that click opened") and api.deleted == ["/posts/999"]
    assert page.url == POSTS and r["url"] == POSTS


def test_when_the_user_asks_for_the_new_post_button_nothing_is_undone(ctx, api, monkeypatch):
    b, tabs = edge(ctx)
    ctx.user_text = "open blogger and click the New post button"
    monkeypatch.setattr(br, "op_click", lambda p, target: (p.goto(NEW), {"url": p.url})[1])
    r = b.click("New post")
    assert "left_editor" not in r and api.calls == [] and tabs.pages[-1].url == NEW


def test_an_existing_posts_editor_is_left_alone(ctx, monkeypatch):
    api = Api({"777": {"id": "777", "title": "My first story", "content": "<p>Hi</p>", "status": "DRAFT",
                       "updated": now_iso()}})
    monkeypatch.setattr(blog_mod, "blogger_request", api)
    b, tabs = edge(ctx)
    r = b.goto(OLD)
    assert "left_editor" not in r and api.deleted == [] and tabs.pages[-1].url == OLD


def test_an_old_empty_draft_the_user_opened_on_purpose_is_not_deleted(ctx, monkeypatch):
    api = Api({"777": {"id": "777", "title": "", "content": "", "status": "DRAFT", "updated": now_iso(90)}})
    monkeypatch.setattr(blog_mod, "blogger_request", api)
    b, tabs = edge(ctx)
    r = b.goto(OLD)
    assert "left_editor" not in r and api.deleted == []


def test_other_sites_never_touch_the_blogger_api(ctx, api):
    b, tabs = edge(ctx)
    r = b.goto("https://example.com/news")
    assert "left_editor" not in r and api.calls == []
    b.goto(STATS)
    assert api.calls == []                                             # a dashboard page isn't an editor


def test_a_new_editor_without_a_post_number_is_still_left_at_once(ctx, api):
    b, tabs = edge(ctx)
    r = b.goto(CREATE)                                                 # no post number to delete (repair sweeps it)
    assert r["left_editor"].startswith("that address opened") and tabs.pages[-1].url == "about:blank"
    assert api.deleted == []


def test_leave_reports_the_address_it_saw_so_a_late_post_number_is_used(ctx, api):
    b, tabs = edge(ctx)
    b.goto("https://example.com")
    tabs.pages[-1].url = NEW                                           # the editor got its number after landing
    from jarvis import blogger_map as bm
    note = bm.leave_new_editor(ctx, b, CREATE, back=lambda: b.leave(CREATE))
    assert "deleted the empty draft" in note and api.deleted == ["/posts/999"]
    assert tabs.pages[-1].url == "about:blank"


def test_a_broken_guard_never_breaks_browsing(ctx):
    b, tabs = edge(ctx)
    b.guard = lambda *a, **k: 1 / 0
    assert b.goto("https://example.com")["url"] == "https://example.com"


def test_every_session_browser_gets_the_guard_but_test_fakes_are_untouched(ctx):
    b = br.get_browser(ctx)
    assert callable(b.guard)

    class Fake:
        pass
    c2 = SkillContext(config={}, memory=None)
    c2._browser = Fake()
    assert not hasattr(br.get_browser(c2), "guard")


def test_browse_web_tells_the_user_when_an_address_was_undone(ctx, api):
    edge(ctx)
    with pytest.raises(SkillError, match="that address opened Blogger's New post editor.*Tell the user"):
        BrowseWeb(ctx).run(url=EARNINGS)


# ---- page watches saved before earnings moved to AdSense ----
def test_an_old_earnings_watch_is_mended_to_adsense(ctx):
    old = watchers.new_watch("the Blogger earnings page", EARNINGS, "AdSense approves the blog", 3, False)
    watchers.save(ctx.memory, [old])
    (w,) = watchers.load(ctx.memory)
    assert w["url"] == watchers.ADSENSE and w["label"] == "AdSense" and w["id"] == old["id"]


def test_due_checks_of_an_old_earnings_watch_never_open_blogger(ctx, monkeypatch):
    old = watchers.new_watch("the Blogger earnings page", EARNINGS, "AdSense approves the blog", 3, False)
    old["next_at"] = 0
    watchers.save(ctx.memory, [old])
    opened = []

    class B:
        def open_in_tab(self, url, **k):
            opened.append(url)
            return {"url": url, "title": "AdSense", "text": "Getting ready", "elements": []}
    assert watchers.run_due(ctx, notify=lambda m: None, browser=B()) == 1
    assert opened == [watchers.ADSENSE]
    assert watchers.load(ctx.memory)[0]["url"] == watchers.ADSENSE
    assert EARNINGS not in ctx.memory.kv_get(watchers.KEY, "")          # saved mended, not just read mended


@pytest.mark.parametrize("url", [NEW, CREATE, EARNINGS])
def test_a_watch_never_opens_an_editor_address(ctx, url):
    class B:
        def open_in_tab(self, *a, **k):
            raise AssertionError("opened an editor address")
    res = watchers.check(ctx, {"url": url, "until": "x"}, browser=B())
    assert res["state"] == "error" and "empty draft" in res["error"]


def test_a_new_watch_never_points_at_an_editor_address(ctx):
    for asked in (NEW, CREATE, EARNINGS, "the earnings page"):
        label, url = watchers.resolve(ctx, asked)
        assert not watchers.never_open(url), (asked, url)
    ctx.config["blog"] = {}                          # no blog id: the address can't be mapped to a dashboard page
    with pytest.raises(ValueError, match="empty draft"):
        watchers.resolve(ctx, NEW)
