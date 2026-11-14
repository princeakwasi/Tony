"""'Pressed Post but the site didn't confirm it' on BOTH Facebook and X: the posts had most likely gone through (X moves
to your home timeline, which has a Post button of its own). Success is now recognised properly, an unclear result is
checked on the user's profile, and a retry looks first so nothing is posted twice."""
from types import SimpleNamespace

from jarvis.integrations import browser as br
from jarvis.skills import SkillContext
from jarvis.skills import blog

URL = "https://storyhubentertainment.blogspot.com/2026/11/2025-in-review-scandals-that-defined.html"
TITLE = "2025 in Review: The Scandals That Defined Ghana’s Showbiz Year"


class Page:
    def __init__(self, url, closed=False, body=""):
        self.url, self.closed, self.body, self.visited = url, closed, body, []

    def is_closed(self):
        return self.closed


class Handle:
    def __init__(self, visible=True, detached=False):
        self.visible, self.detached = visible, detached

    def is_visible(self):
        if self.detached:
            raise RuntimeError("Element is not attached to the DOM")
        return self.visible


def test_going_from_the_share_page_to_the_timeline_means_posted():
    page = Page("https://x.com/home")                               # X's own Post button is on this page too
    assert br._moved_on(page, "https://x.com/intent/post?text=a&url=b", Handle(visible=True))


def test_the_pressed_button_going_away_means_posted():
    page = Page("https://www.facebook.com/sharer/sharer.php?u=x")
    assert br._moved_on(page, page.url, Handle(visible=False))
    assert br._moved_on(page, page.url, Handle(detached=True))
    assert br._moved_on(Page("x", closed=True), "x", None)
    assert not br._moved_on(page, page.url, Handle(visible=True))    # still sitting there: not yet


def test_marks_are_specific_to_this_post():
    marks = br.verify_marks(URL, TITLE, "Here are the scandals that shook Ghana showbiz in 2025")
    assert "2025 in review the scandals that" in marks and "2025-in-review-scandals-that-defined" in marks
    assert not any("storyhubentertainment" == m for m in marks)       # not just the blog's name


class XProfile:
    """x.com/home -> the profile link -> the profile shows the new post's card."""

    def __init__(self, shows_post=True):
        self.url, self.shows = "about:blank", shows_post

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def evaluate(self, js):
        return "/akwasi_b" if "AppTabBar_Profile_Link" in js and self.url.endswith("/home") else None

    def wait_for_timeout(self, ms):
        pass

    def inner_text(self, sel):
        if self.url.endswith("/akwasi_b") and self.shows:
            return "Akwasi @akwasi_b · 2m\n2025 in Review: The Scandals That Defined Ghana’s Showbiz Year\nstoryhub..."
        return "Akwasi @akwasi_b · 3d\nOlder post about gold prices"


def test_the_profile_check_finds_the_post_or_not():
    marks = br.verify_marks(URL, TITLE)
    assert br.op_verify_shared(XProfile(True), "x", marks)
    assert not br.op_verify_shared(XProfile(False), "x", marks)


def test_a_retry_looks_first_and_never_posts_twice(memory, monkeypatch):
    ctx = SkillContext(config={"blog": {}}, memory=memory, router=None)
    monkeypatch.setattr("jarvis.skills.browser_skills.OpenEdgeWindow.run", lambda self, url="": "ok")
    posted = []

    class B:
        def verify_shared(self, net, marks):
            return True                                              # it did go through earlier

        def share(self, *a, **k):
            posted.append(a)
            return {"status": "posted"}
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda c: B())
    shares = {}
    lines = blog.share_from_own_accounts(ctx, URL, "Teaser", ["facebook", "x"], shares, again=True, title=TITLE,
                                         retrying=True)
    assert not posted and all("already on your profile" in l for l in lines)
    assert shares["facebook"].startswith("posted") and shares["x"].startswith("posted")
