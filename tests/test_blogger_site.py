"""Tony learns every Blogger page, opens the right one, clicks only buttons that are really there, and sends a picture."""
import pytest

from jarvis import blogger_map as bm
from jarvis import channels
from jarvis.skills import SkillContext
from jarvis.skills import blogger_site
from jarvis.skills.base import SkillError
from jarvis.skills.blogger_site import BloggerPage, LearnBlogger
from jarvis.skills.sharing import SendScreenshot

BID = "123456"
PNG = b"\x89PNG\r\n\x1a\nfake"


def page_for(url):
    if "/stats/" in url:
        return {"url": url, "title": "Stats", "text": "Today 12 Yesterday 30 All time 1,250",
                "elements": [[1, "link", "Posts", f"/blog/posts/{BID}"], [2, "button", "Last 30 days", ""],
                             [3, "link", "Reading List", "/readinglist"],
                             [4, "link", "Campaigns", f"/blog/campaigns/{BID}"]]}
    if "/posts/" in url:
        return {"url": url, "title": "Posts", "text": "All (40) Drafts (5) Published (35)",
                "elements": [[1, "button", "Drafts (5)", ""], [2, "button", "Published (35)", ""],
                             [3, "link", "My first story", f"/blog/post/edit/{BID}/777"],
                             [4, "link", "New post", f"/blog/post/create/{BID}"]]}
    return {"url": url, "title": url.rsplit("/", 2)[-2].title(), "text": "page", "elements": []}


class FakeBrowser:
    def __init__(self, login=False):
        self.visits, self.clicks, self.shots, self.login, self.cur = [], [], [], login, None
        self.redirect, self.tab_opens = None, 0

    def goto(self, url):
        self.visits.append(url)
        self.cur = dict(page_for(url), login=self.login)
        if self.redirect and self.redirect[0] in url:
            self.cur["url"], self.cur["title"] = self.redirect[1], "Edit post"
        return self.cur

    def open_in_tab(self, url, reuse="", front=True, wait_ms=0):
        self.tab_opens += 1
        return self.goto(url)

    def read(self):
        return self.cur

    def click(self, n):
        self.clicks.append(n)
        label = next(e[2] for e in self.cur["elements"] if str(e[0]) == n)
        self.cur = dict(self.cur, text=f"showing {label}: My first draft, Another draft")
        return self.cur

    def screenshot(self, path):
        open(path, "wb").write(PNG)
        self.shots.append(path)
        return path


@pytest.fixture
def setup(memory, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(channels, "send_file", lambda p, c="": sent.append((p, c)) or "Telegram")
    monkeypatch.setattr(blogger_site, "_sleep", lambda s: None)
    ctx = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                               "python": {"workdir": str(tmp_path)}}, memory=memory)
    ctx._browser = FakeBrowser()
    return ctx, sent


def test_learns_every_page_including_sidebar_extras(setup):
    ctx, _ = setup
    out = LearnBlogger(ctx).run()
    data = bm.load(ctx.memory)
    assert {"posts", "stats", "comments", "settings", "theme", "campaigns"} <= set(data["pages"])
    assert "earnings" not in data["pages"]                                    # earnings redirects to the editor: never browsed
    assert not any("readinglist" in v for v in ctx._browser.visits)          # not this blog's page
    assert not any("/earnings" in v for v in ctx._browser.visits)            # and the earnings URL is never even opened
    assert "Last 30 days" in out and "stats" in out
    assert LearnBlogger(ctx).run(show=True).startswith("Your Blogger pages")


def test_dashboard_screenshot_opens_stats_and_sends_picture(setup):
    ctx, sent = setup
    out = BloggerPage(ctx).run(page="the blogger dashboard")
    assert ctx._browser.visits == [f"https://www.blogger.com/blog/stats/week/{BID}"]
    assert sent and "Blogger stats" in sent[0][1]
    assert "Today 12 Yesterday 30" in out and "WHAT THE PAGE SHOWS" in out


def test_clicks_the_named_button_then_screenshots(setup):
    ctx, sent = setup
    out = BloggerPage(ctx).run(page="posts", click=["Drafts"])
    assert ctx._browser.clicks == ["1"]
    assert "My first draft" in out and "after clicking 'Drafts (5)'" in sent[0][1]


def test_missing_button_is_reported_never_substituted(setup):
    ctx, sent = setup
    with pytest.raises(SkillError) as e:
        BloggerPage(ctx).run(page="posts", click=["Scheduled"])
    assert "no button or link called 'Scheduled'" in str(e.value) and "Drafts (5)" in str(e.value)
    assert ctx._browser.clicks == [] and not sent


def test_sign_in_page_is_said_plainly(setup):
    ctx, _ = setup
    ctx._browser = FakeBrowser(login=True)
    with pytest.raises(SkillError, match="sign in"):
        BloggerPage(ctx).run(page="comments")


def test_send_screenshot_of_dashboard_uses_the_same_route(setup):
    ctx, sent = setup
    out = SendScreenshot(ctx).run(open="blogger dashboard")
    assert "/stats/week/" in ctx._browser.visits[0] and sent and "WHAT THE PAGE SHOWS" in out


def test_risky_clicks_ask_first(setup):
    ctx, _ = setup
    sk = BloggerPage(ctx)
    assert sk.is_risky({"page": "posts", "click": ["Delete"]})
    assert not sk.is_risky({"page": "posts", "click": ["Drafts"]})


@pytest.mark.parametrize("what,name", [("stats", "stats"), ("my blogger comments", "comments"),
                                       ("the theme", "theme"), ("blogger", "stats")])
def test_find_page(what, name):
    assert bm.find_page({}, BID, what)[0] == name


def test_match_control_exact_before_partial():
    els = [[1, "button", "Published (35)", ""], [2, "button", "Publish", ""]]
    assert bm.match_control(els, "publish") == ("2", "Publish")
    assert bm.match_control(els, "published") == ("1", "Published (35)")
    assert bm.match_control(els, "scheduled") is None


def test_learning_never_opens_post_editors_or_new_post(setup):
    ctx, _ = setup
    LearnBlogger(ctx).run()
    assert not any("/post/" in v for v in ctx._browser.visits)
    assert not any("story" in n or "new post" in n for n in bm.load(ctx.memory)["pages"])


def test_an_old_map_with_editors_and_earnings_is_cleaned(setup):
    ctx, _ = setup
    bm.save(ctx.memory, {"blog_id": BID, "pages": {
        "comments": {"url": f"https://www.blogger.com/blog/comments/published/{BID}"},
        "earnings": {"url": f"https://www.blogger.com/blog/earnings/{BID}"},     # redirecting section, now dropped
        "my first story": {"url": f"https://www.blogger.com/blog/post/edit/{BID}/777"}}})  # an editor, dropped
    assert list(bm.load(ctx.memory)["pages"]) == ["comments"]


def test_landing_somewhere_else_is_said_plainly(setup):
    ctx, sent = setup
    ctx._browser.redirect = ("/comments/", f"https://www.blogger.com/blog/post/edit/{BID}/777")
    with pytest.raises(SkillError) as e:
        BloggerPage(ctx).run(page="comments")
    assert "showed “Edit post”" in str(e.value) and "NOT on the comments page" in str(e.value) and not sent


def test_clicking_the_page_own_name_is_skipped(setup):
    ctx, sent = setup
    out = BloggerPage(ctx).run(page="posts", click=["Posts"])
    assert ctx._browser.clicks == [] and sent and "WHAT THE PAGE SHOWS" in out


def test_learning_failure_to_land_is_not_learned_under_that_name(setup):
    ctx, _ = setup
    ctx._browser.redirect = ("/comments/", f"https://www.blogger.com/blog/post/edit/{BID}/777")
    data = bm.load(ctx.memory) or bm.learn(ctx, ctx._browser, sleep=lambda s: None)
    assert "comments" not in data["pages"] and any("comments" in f for f in data["failed"])


def test_section_urls():
    assert bm.is_section_url(f"https://www.blogger.com/blog/comments/published/{BID}", BID)
    assert not bm.is_section_url(f"https://www.blogger.com/blog/post/edit/{BID}/5", BID)
    assert not bm.is_section_url(f"https://www.blogger.com/blog/post/create/{BID}", BID)
    assert not bm.is_section_url("https://www.blogger.com/blog/posts/999", BID)
    assert bm.landed_ok(f"https://www.blogger.com/blog/stats/week/{BID}", f"https://www.blogger.com/blog/stats/month/{BID}")


# ---------- "The Blogger page opened was about:blank" ----------
class ReconnectingBrowser(FakeBrowser):
    """Opens the page fine, but the connection to Edge drops before the read: the read lands on a blank tab."""
    def __init__(self, blank_opens=0):
        super().__init__()
        self.blank_opens, self.tab_reads, self.tab_shots = blank_opens, [], []

    def goto(self, url):
        if self.blank_opens > 0:
            self.blank_opens -= 1
            self.visits.append(url)
            self.cur = {"url": "about:blank", "title": "", "text": "", "elements": []}
            return self.cur
        r = super().goto(url)
        self.real = r
        self.cur = {"url": "about:blank", "title": "", "text": "", "elements": []}   # what a plain read() now sees
        return r

    def read_tab(self, prefix):
        self.tab_reads.append(prefix)
        assert self.real["url"].startswith(prefix)
        self.cur = self.real
        return self.real

    def screenshot_tab(self, prefix, path):
        open(path, "wb").write(PNG)
        self.tab_shots.append(prefix)
        return path


def test_a_read_that_lands_on_a_blank_tab_reads_the_opened_tab_instead(setup):
    ctx, sent = setup
    ctx._browser = ReconnectingBrowser()
    out = BloggerPage(ctx).run(page="stats")
    assert ctx._browser.tab_reads == [f"https://www.blogger.com/blog/stats/week/{BID}"]
    assert "Today 12 Yesterday 30" in out and "about:blank" not in out
    assert ctx._browser.tab_shots == [f"https://www.blogger.com/blog/stats/week/{BID}"]    # the picture of THAT tab
    assert sent


def test_a_tab_that_stays_blank_is_opened_once_more(setup):
    ctx, sent = setup
    ctx._browser = ReconnectingBrowser(blank_opens=1)
    out = BloggerPage(ctx).run(page="stats")
    assert len(ctx._browser.visits) == 2 and "Today 12" in out


def test_a_tab_that_never_loads_is_said_plainly(setup):
    ctx, sent = setup
    ctx._browser = ReconnectingBrowser(blank_opens=5)
    with pytest.raises(SkillError, match="stayed empty"):
        BloggerPage(ctx).run(page="stats")
    assert not sent


class EdgeKeepsBlank(ReconnectingBrowser):
    """Edge keeps giving an empty tab; Tony can move to Chrome, where the page opens."""
    app_name = "Edge"

    def __init__(self):
        super().__init__(blank_opens=5)
        self.switched = []

    def use_chrome(self, why):
        self.switched.append(why)
        self.app_name, self.blank_opens = "Chrome", 0
        return True


def test_edge_that_keeps_giving_a_blank_tab_hands_over_to_chrome(setup):
    # "If Edge is having problems let Tony use Google Chrome in replace to Edge"
    ctx, sent = setup
    ctx._browser = EdgeKeepsBlank()
    out = BloggerPage(ctx).run(page="stats")
    assert len(ctx._browser.switched) == 1 and "about:blank" in ctx._browser.switched[0]
    assert "Today 12" in out and sent


def test_a_blank_tab_in_chrome_too_is_said_with_the_right_browser_name(setup):
    ctx, sent = setup

    class AlsoBlank(EdgeKeepsBlank):
        def use_chrome(self, why):
            self.switched.append(why)
            self.app_name = "Chrome"        # moved, but Chrome's tab stays empty too
            return True
    ctx._browser = AlsoBlank()
    with pytest.raises(SkillError, match="my Chrome tab stayed empty"):
        BloggerPage(ctx).run(page="stats")
    assert not sent


# ---- "Edge kept giving me an empty tab ... so I've switched to Google Chrome ... please sign in" ----------------------
# A blank tab is mended in Edge first (reconnect + fresh tab, then Tony's own window restarted); Chrome only after that.

class MendableEdge(EdgeKeepsBlank):
    def __init__(self, fixed_by):
        super().__init__()
        self.fixed_by, self.steps, self.blank_opens = fixed_by, [], 50

    def reset(self):
        self.steps.append("reset")
        if self.fixed_by == "reset":
            self.blank_opens = 0

    def restart_window(self, force=False):
        self.steps.append("restart")
        if self.fixed_by == "restart":
            self.blank_opens = 0
        return "restarted my Edge window"


@pytest.mark.parametrize("fixed_by", ["reset", "restart"])
def test_a_blank_tab_is_mended_in_edge_before_moving_to_chrome(setup, fixed_by):
    ctx, sent = setup
    ctx._browser = MendableEdge(fixed_by)
    out = BloggerPage(ctx).run(page="stats")
    assert "Today 12" in out and ctx._browser.switched == []
    assert ctx._browser.steps == (["reset"] if fixed_by == "reset" else ["reset", "restart"])


def test_chrome_only_when_mending_edge_didnt_help(setup):
    ctx, sent = setup
    ctx._browser = MendableEdge(fixed_by="nothing")
    out = BloggerPage(ctx).run(page="stats")
    assert ctx._browser.steps == ["reset", "restart"] and len(ctx._browser.switched) == 1
    assert "restarted my Edge window" in ctx._browser.switched[0] and "Today 12" in out


def test_a_tab_that_never_loads_doesnt_hand_work_to_the_user(setup):
    ctx, sent = setup
    ctx._browser = ReconnectingBrowser(blank_opens=50)
    with pytest.raises(SkillError) as e:
        BloggerPage(ctx).run(page="stats")
    assert "nothing is needed from them" in str(e.value) and "closing" not in str(e.value)
