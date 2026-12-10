"""The 10 Dec report: 'couldn't find or press the Post button (Locator.click: Timeout)'. Facebook's Post button is
often a stale/re-rendered or unnamed div[role=button] that the role locator can't click. op_share now falls back to a
live JS click by the button's visible text, so the share goes through instead of failing."""
from jarvis.integrations import browser as br


class FbButton:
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
        return not self.page.posted          # the composer's Post button is gone once the post is sent

    def click(self, timeout=None):
        raise Exception("Locator.click: Timeout 8000ms exceeded")   # the located click fails, like in the report


class EmptyBox:
    @property
    def first(self):
        return self

    def count(self):
        return 0


class FbPage:
    def __init__(self, fallback_works=True):
        self.url = "about:blank"
        self.posted = False
        self.fallback_works = fallback_works
        self.evals = []

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def wait_for_timeout(self, ms):
        pass

    def is_closed(self):
        return False

    def inner_text(self, sel):
        return ""                            # the site shows no explicit confirmation; _moved_on detects it

    def get_by_role(self, role, name=None):
        return FbButton(self)

    def locator(self, sel):
        return EmptyBox()

    def evaluate(self, js):
        self.evals.append(js)
        if "password" in js:
            return False                     # _needs_login check: not a login page
        if "tweetButton" in js or "want =" in js:     # the Post/Share fallback
            if self.fallback_works:
                self.posted = True
                return "Post"
            return ""
        return False


def test_js_fallback_presses_facebook_post_when_the_located_click_times_out():
    page = FbPage(fallback_works=True)
    r = br.op_share(page, "facebook", "https://b.com/p", "Ghana's influencer economy is booming")
    assert r["status"] == "posted"
    assert any("tweetButton" in e or "want =" in e for e in page.evals)   # the fallback was used


def test_if_no_post_button_can_be_pressed_it_fails_cleanly_for_retry():
    page = FbPage(fallback_works=False)
    r = br.op_share(page, "facebook", "https://b.com/p", "Ghana's influencer economy is booming")
    assert r["status"] == "failed" and "Post button" in r["detail"]


def test_press_post_helper_tries_locator_then_js():
    class OKButton:
        @property
        def first(self):
            return self
        def click(self, timeout=None):
            return None                      # the located click works: no fallback needed
    class P:
        def __init__(self):
            self.called = False
        def evaluate(self, js):
            self.called = True
            return ""
    p = P()
    assert br._press_post(p, OKButton()) == (True, "") and p.called is False
