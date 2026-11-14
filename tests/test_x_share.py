"""X said nothing after Post and the post wasn't found on the profile: Tony now waits for the button to be ready,
presses again once if the click didn't land, reads X's own answer (duplicate = already posted, security check,
errors), matches the title whatever the apostrophe style, and sends a picture of what X showed."""
import json

import pytest

from jarvis.integrations import browser as br
from jarvis.skills import SkillContext
from jarvis.skills import blog


class Btn:
    def __init__(self, page):
        self.page = page

    @property
    def first(self):
        return self

    def count(self):
        return 1

    def is_enabled(self):
        return True

    def get_attribute(self, name):
        return "false"

    def element_handle(self, timeout=None):
        return self

    def is_visible(self):
        return not self.page.gone

    def click(self, timeout=None):
        self.page.clicks += 1
        if self.page.posts_on_click is not None and self.page.clicks >= self.page.posts_on_click:
            self.page.gone = True


class XPage:
    """X's share page: `after_click` is what its text says once Post was pressed."""

    def __init__(self, after_click="", posts_on_click=None):
        self.url, self.clicks, self.gone, self.after, self.posts_on_click = "about:blank", 0, False, after_click, posts_on_click

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js):
        return False

    def locator(self, sel):
        return Btn(self)

    def is_closed(self):
        return False

    def inner_text(self, sel):
        return self.after if self.clicks else "What is happening?! Post"


def share(page):
    return br.op_share(page, "x", "https://b.com/p", "Ghana's influencer economy is booming")


def test_x_saying_already_posted_counts_as_shared():
    assert share(XPage("Whoops! You already said that."))["status"] == "posted"


def test_a_security_check_is_reported_as_such():
    r = share(XPage("Help us verify you're a human. Authenticate your account."))
    assert r["status"] == "blocked" and "security check" in r["detail"] and "verify you're a human" in r["detail"]


def test_x_errors_are_quoted():
    r = share(XPage("Something went wrong, but don't fret — let's give it another shot."))
    assert r["status"] == "failed" and "Something went wrong" in r["detail"]


def test_a_click_that_didnt_land_is_pressed_once_more():
    page = XPage(posts_on_click=2)                   # the first press did nothing; the second posted
    assert share(page)["status"] == "posted" and page.clicks == 2


def test_apostrophe_styles_dont_hide_the_post():
    marks = br.verify_marks("https://b.com/2026/11/ghanas-influencer-economy-everybody-is.html",
                            "Ghana's Influencer Economy: Everybody is Famous, But Who Is Building?")
    shown = br._words("Story Hub @storyhub · 1m Ghana’s Influencer Economy: Everybody is Famous, But Who Is Building?")
    assert any(br._words(m) in shown for m in marks)


@pytest.fixture
def ctx(memory, monkeypatch):
    monkeypatch.setattr("jarvis.skills.browser_skills.OpenEdgeWindow.run", lambda self, url="": "ok")
    return SkillContext(config={"blog": {}}, memory=memory, router=None)


def fake(monkeypatch, result):
    class B:
        def share(self, net, url, caption, title=""):
            return dict(result)
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda c: B())


def test_a_security_check_is_told_plainly_and_not_retried_blindly(ctx, monkeypatch):
    fake(monkeypatch, {"status": "blocked", "detail": "X asked for a security check (“verify you're human”)"})
    lines = blog.share_from_own_accounts(ctx, "https://b.com/p", "T", ["x"], {}, title="T")
    assert "complete that check once in my Edge window" in lines[0]
    assert json.loads(ctx.memory.kv_get(blog.SHARE_RETRY, "[]")) == []


def test_the_picture_of_what_x_showed_is_sent(ctx, monkeypatch, tmp_path):
    from jarvis import channels
    pic = tmp_path / "x.png"
    pic.write_bytes(b"PNG")
    fake(monkeypatch, {"status": "failed", "detail": "pressed Post, but the post isn't on your profile",
                       "screenshot": str(pic)})
    sent = []
    ch = type("C", (), {"send_file": lambda self, p, c="": sent.append((p, c)) or "Telegram",
                        "confirm": lambda s, d: True, "ask": lambda s, q, o: None})()
    channels.use(ch)
    try:
        lines = blog.share_from_own_accounts(ctx, "https://b.com/p", "T", ["x"], {}, title="T")
    finally:
        channels.use(None)
    assert sent and sent[0][1] == "What X showed after I pressed Post" and "I sent you a picture" in lines[0]



# ---- Facebook: the same handling, plus Facebook's own answers ------------------------------------------------------

class FbBtn(Btn):
    pass


class FbPage(XPage):
    def get_by_role(self, role, name=None):
        return FbBtn(self)


def share_fb(page):
    return br.op_share(page, "facebook", "https://b.com/p", "Ghana's influencer economy is booming")


def test_facebook_refusing_the_link_is_reported_not_retried():
    r = share_fb(FbPage("Your content couldn't be shared, because this link goes against our Community Standards."))
    assert r["status"] == "rejected" and "Facebook refused the link" in r["detail"]


def test_facebook_identity_check_is_reported():
    r = share_fb(FbPage("Confirm your identity to continue"))
    assert r["status"] == "blocked" and "Facebook asked for a security check" in r["detail"]


def test_facebook_posting_limit_is_a_normal_failure():
    r = share_fb(FbPage("We limit how often you can post, comment or do other things in a given amount of time."))
    assert r["status"] == "failed" and "We limit how often" in r["detail"]


def test_facebook_click_that_didnt_land_is_pressed_again():
    page = FbPage(posts_on_click=2)
    assert share_fb(page)["status"] == "posted" and page.clicks == 2


def test_a_refused_link_isnt_queued_for_retries(ctx, monkeypatch):
    fake(monkeypatch, {"status": "rejected", "detail": "Facebook refused the link: “goes against our Community Standards”"})
    lines = blog.share_from_own_accounts(ctx, "https://b.com/p", "T", ["facebook"], {}, title="T")
    assert "Retrying won't change that" in lines[0] and "ask Facebook to review it" in lines[0]
    assert json.loads(ctx.memory.kv_get(blog.SHARE_RETRY, "[]")) == []
