"""Tony kept opening Blogger's 'New post' editor (and Blogger saves an EMPTY DRAFT the moment it opens). Four ways led
there: blogger_page clicking a label the MODEL named 'New post' (an exact match was allowed), blogger_page 'looking
inside' every drop-down (New post can say it has a menu), browser_click by NUMBER (the approval only says "click '7'"),
and opening the editor's address. Now one rule everywhere: only when the user's OWN message says to click it. And if a
click lands in a brand-new empty editor anyway, Tony goes straight back and deletes that empty draft."""
import datetime as dt

import pytest

from jarvis import blogger_map as bm
from jarvis import channels
from jarvis.skills import SkillContext
from jarvis.skills import blog as blog_mod
from jarvis.skills import blogger_site
from jarvis.skills.base import SkillError
from jarvis.skills.blogger_site import BloggerPage
from jarvis.skills.browser_skills import BrowserClick, BrowseWeb
from jarvis.skills.computer import ClickOnScreen
from jarvis.skills.sharing import SendScreenshot

BID = "123456"
POSTS = f"https://www.blogger.com/blog/posts/{BID}"
NEW = f"https://www.blogger.com/blog/post/edit/{BID}/999"        # where Blogger's New post button lands
OLD = f"https://www.blogger.com/blog/post/edit/{BID}/777"        # an existing post's editor


class Blogger:
    """Blogger's Posts page as Tony's browser reads it; New post says it has a menu (aria-haspopup)."""
    def __init__(self):
        self.clicks, self.backs, self.cur = [], 0, None

    def posts(self):
        return {"url": POSTS, "title": "Posts", "text": "All (40) Drafts (5)",
                "elements": [[1, "button", "Published (35)", ""], [2, "menu", "New post", ""],
                             [3, "link", "My first story", OLD], [4, "button", "Share", ""]]}

    def goto(self, url):
        self.cur = self.posts() if "/posts/" in url else {"url": url, "title": "x", "text": "", "elements": []}
        return self.cur

    def open_in_tab(self, url, reuse="", front=True, wait_ms=0):
        return self.goto(url)

    def read(self):
        return self.cur

    def click(self, n):
        n = str(n)
        self.clicks.append(n)
        label = next(e[2] for e in self.cur["elements"] if str(e[0]) == n)
        if label == "New post" or label == "Share":           # 'Share' here: an unlabeled-looking surprise
            self.cur = {"url": NEW, "title": "Edit post", "text": "", "elements": []}
        elif label == "My first story":
            self.cur = {"url": OLD, "title": "Edit post", "text": "My first story", "elements": []}
        return self.cur

    def back(self):
        self.backs += 1
        self.cur = self.posts()
        return self.cur

    def press(self, key):
        return self.cur

    def screenshot(self, path):
        open(path, "wb").write(b"png")
        return path


@pytest.fixture
def ctx(memory, tmp_path, monkeypatch):
    api = {"deleted": []}
    now = dt.datetime.now(dt.timezone.utc).isoformat()

    def request(c, method, path, **kw):
        if method == "DELETE":
            api["deleted"].append(path)
            return {}
        if path == "/posts/999":
            return {"id": "999", "title": "", "content": "", "status": "DRAFT", "updated": now}
        if path == "/posts/777":
            return {"id": "777", "title": "My first story", "content": "<p>Hello</p>", "status": "DRAFT",
                    "updated": now}
        raise RuntimeError("404 not found")
    monkeypatch.setattr(blog_mod, "blogger_request", request)
    monkeypatch.setattr(blogger_site, "_sleep", lambda s: None)
    monkeypatch.setattr(channels, "send_file", lambda p, c="": "Telegram")
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    c._browser = Blogger()
    c.api = api
    return c


# ---- the rule -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said", ["open my new post", "what's new on my blog?", "write a new post about Ghana",
                                  "show me the new posts", "check my drafts", "don't click new post",
                                  "never press New post again"])
def test_only_an_explicit_request_allows_it(said):
    assert not bm.may_create(said), said


@pytest.mark.parametrize("said", ["click New post", "click on the + New post button", "press create",
                                  "open a blank editor"])
def test_explicit_requests_still_work(said):
    assert bm.may_create(said), said


def test_the_matcher_never_picks_it_even_by_its_exact_name():
    els = [[1, "button", "Drafts", ""], [2, "button", "New post", ""]]
    assert bm.match_control(els, "New post") is None
    assert bm.match_control(els, "new") is None
    assert bm.match_control(els, "New post", allow_create=True) == ("2", "New post")


def test_looking_inside_menus_never_opens_it():
    assert bm.menus([[1, "menu", "New post", ""], [2, "menu", "Last 7 days", ""]]) == [("2", "Last 7 days")]


# ---- route 1 and 2: blogger_page -------------------------------------------------------------------------------------
def test_blogger_page_refuses_the_models_new_post_click(ctx):
    ctx.user_text = "open my new post"
    with pytest.raises(SkillError, match="EMPTY DRAFT"):
        BloggerPage(ctx).run(page="posts", click=["New post"])
    assert ctx._browser.clicks == []


def test_blogger_page_never_clicks_it_to_look_for_something(ctx):
    ctx.user_text = "show me my drafts"
    with pytest.raises(SkillError, match="no button or link called 'Drafts'"):
        BloggerPage(ctx).run(page="posts", click=["Drafts"])
    assert "2" not in ctx._browser.clicks                     # the New post 'menu' was never opened


def test_clicking_a_post_title_opens_that_post(ctx):
    ctx.user_text = "open my first story"
    out = BloggerPage(ctx).run(page="posts", click=["My first story"], screenshot=False)
    assert "My first story" in out and ctx._browser.backs == 0 and ctx.api["deleted"] == []


def test_a_click_that_lands_in_a_new_empty_post_is_undone_at_once(ctx):
    ctx.user_text = "click share"
    with pytest.raises(SkillError, match="went straight back and deleted the empty draft"):
        BloggerPage(ctx).run(page="posts", click=["Share"])
    assert ctx._browser.backs == 1 and ctx.api["deleted"] == ["/posts/999"]


def test_when_the_user_says_click_new_post_it_is_clicked(ctx):
    ctx.user_text = "click New post"
    out = BloggerPage(ctx).run(page="posts", click=["New post"], screenshot=False)
    assert "clicked 'New post'" in out and ctx._browser.backs == 0 and ctx.api["deleted"] == []


# ---- route 3: browser_click by number --------------------------------------------------------------------------------
def test_browser_click_by_number_is_refused_before_asking(ctx):
    ctx._browser.goto(POSTS)
    ctx.user_text = "open my latest post"
    assert "EMPTY DRAFT" in BrowserClick(ctx).precheck({"target": "2"})
    assert BrowserClick(ctx).precheck({"target": "3"}) is None              # a post title is fine
    assert "EMPTY DRAFT" in BrowserClick(ctx).precheck({"target": "New post"})


def test_browser_click_backs_out_of_a_surprise_new_post(ctx):
    ctx._browser.goto(POSTS)
    ctx.user_text = "click share"
    with pytest.raises(SkillError, match="went straight back"):
        BrowserClick(ctx).run(target="4")
    assert ctx.api["deleted"] == ["/posts/999"]


def test_existing_posts_are_never_backed_out_of_or_deleted(ctx):
    ctx._browser.goto(POSTS)
    ctx.user_text = "open my first story"
    BrowserClick(ctx).run(target="3")
    assert ctx._browser.backs == 0 and ctx.api["deleted"] == []


def test_nothing_is_checked_off_blogger_or_before_the_browser_starts(ctx):
    ctx.user_text = "open my latest post"
    ctx._browser.cur = {"url": "https://example.com", "elements": [[2, "button", "New post", ""]]}
    assert BrowserClick(ctx).precheck({"target": "2"}) is None
    del ctx._browser
    assert BrowserClick(ctx).precheck({"target": "2"}) is None              # never launches Edge just to check


# ---- route 4: addresses and on-screen clicks ---------------------------------------------------------------------
def test_new_post_addresses_are_refused_but_existing_posts_open(ctx):
    ctx.user_text = "open my new post"
    for url in (f"https://www.blogger.com/blog/post/create/{BID}", f"https://www.blogger.com/blog/post/edit/{BID}/"):
        assert BrowseWeb(ctx).precheck({"url": url}), url
        assert SendScreenshot(ctx).precheck({"open": url}), url
    assert BrowseWeb(ctx).precheck({"url": OLD}) is None


def test_click_on_screen_refuses_the_new_post_button(ctx):
    ctx.user_text = "show me my posts"
    assert ClickOnScreen(ctx).precheck({"target": "the New post button", "window": "blogger"})
    assert ClickOnScreen(ctx).precheck({"target": "the Save button", "window": "word"}) is None


def test_a_post_link_is_never_the_new_post_editor(ctx):
    assert blog_mod.blogger_edit_url(ctx, "") == POSTS
    assert blog_mod.blogger_edit_url(ctx, "777") == OLD
