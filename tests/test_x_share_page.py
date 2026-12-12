"""X's share page opened without a Post button six times in 8 hours and Tony blamed 'a slow connection'. Now he tells
apart: signed out of X (asks you to sign in, stops retrying), a locked account / security check, X's own error page
(reloaded once, then quoted), a renamed Post button, and a page that shows nothing (he writes the post in X's own
compose box instead, else says what X showed and sends a picture)."""
import json

from jarvis.integrations import browser as br
from jarvis.skills import SkillContext, blog

URL, TEXT = "https://b.com/2026/12/attijariwafa.html", "Attijariwafa Bank's 55.22% stake purchase triggers takeover offer"


class Loc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    def _here(self):
        p = self.page
        if "tweetTextarea" in self.sel:
            return p.on_compose and p.compose_box
        return p.posted is False and (p.button or (p.on_compose and p.compose_box))

    def count(self):
        return 1 if self._here() else 0

    def is_enabled(self):
        return True

    def get_attribute(self, name):
        return "false"

    def element_handle(self, timeout=None):
        if not self._here():
            raise TimeoutError("no element")
        return self

    def is_visible(self):
        return self._here()

    def click(self, timeout=None):
        if not self._here():
            raise TimeoutError("not visible")
        if "tweetTextarea" not in self.sel:
            self.page.posted, self.page.url = True, "https://x.com/home"   # X goes to your timeline after posting


class Keys:
    def __init__(self, page):
        self.page = page

    def type(self, text, delay=None):
        self.page.typed += text


class Page:
    def __init__(self, body="", signed_out=False, button=False, named_button=False, compose_box=False,
                 error_until_reload=False):
        self.url, self.body, self.signed_out, self.button = "about:blank", body, signed_out, button
        self.named_button, self.compose_box, self.error_until_reload = named_button, compose_box, error_until_reload
        self.on_compose, self.posted, self.typed, self.reloads, self.shots = False, False, "", 0, []
        self.keyboard = Keys(self)

    def goto(self, url, wait_until=None, timeout=None):
        self.url, self.on_compose = url, "/compose/" in url

    def reload(self, wait_until=None, timeout=None):
        self.reloads += 1
        if self.error_until_reload:
            self.body, self.button = "", True

    def bring_to_front(self):
        pass

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js):
        if js == br.X_SIGNED_OUT_JS:
            return self.signed_out
        if js == br.X_POST_BUTTON_JS:
            return (self.button or self.named_button) and self.posted is False
        if js == br.FB_POST_JS and self.named_button and not self.posted:
            self.posted, self.url = True, "https://x.com/home"
            return "Post"
        return False

    def locator(self, sel):
        return Loc(self, sel)

    def is_closed(self):
        return False

    def inner_text(self, sel):
        return self.body

    def screenshot(self, path):
        self.shots.append(path)


def share(page):
    return br.op_share(page, "x", URL, TEXT)


def test_signed_out_of_x_is_said_plainly_not_blamed_on_the_connection():
    r = share(Page(signed_out=True))                   # /intent/post with Log in / Sign up buttons, no password box
    assert r["status"] == "login"


def test_signed_out_recognised_by_xs_own_words():
    r = share(Page(body="Don’t miss what’s happening. People on X are the first to know. Log in Sign up"))
    assert r["status"] == "login"


def test_a_locked_account_is_a_security_check():
    r = share(Page(body="Your account has been locked. Complete the puzzle to continue."))
    assert r["status"] == "blocked" and "locked" in r["detail"]


def test_xs_error_page_is_reloaded_once_then_quoted():
    page = Page(body="Something went wrong. Try reloading.")
    r = share(page)
    assert r["status"] == "failed" and "Something went wrong" in r["detail"] and page.reloads == 1
    assert "slow or busy connection" not in r["detail"]


def test_xs_error_page_that_recovers_on_reload_posts():
    page = Page(body="Something went wrong. Try reloading.", error_until_reload=True)
    assert share(page)["status"] == "posted" and page.reloads == 1


def test_a_renamed_post_button_is_still_found_and_pressed():
    page = Page(named_button=True)                     # no tweetButton test id, but a button called "Post"
    assert share(page)["status"] == "posted"


def test_a_blank_share_page_falls_back_to_xs_compose_box():
    page = Page(compose_box=True)
    r = share(page)
    assert r["status"] == "posted", r
    assert TEXT in page.typed and URL in page.typed


def test_nothing_anywhere_says_what_x_showed_and_sends_a_picture():
    page = Page(body="Loading…")
    r = share(page)
    assert r["status"] == "failed" and "no Post button" in r["detail"] and "Loading" in r["detail"]
    assert "slow or busy connection" not in r["detail"] and r.get("screenshot") and page.shots


def test_a_blank_page_says_so():
    r = share(Page())
    assert r["status"] == "failed" and "stayed blank" in r["detail"]


def test_the_normal_share_page_still_posts():
    page = Page(button=True)
    assert share(page)["status"] == "posted" and not page.on_compose


def test_a_security_check_stops_the_8_hour_retries(memory):
    ctx = SkillContext(config={"blog": {}}, memory=memory, router=None)
    ctx.memory.kv_set(blog.SHARE_RETRY, json.dumps([{"url": URL, "text": TEXT, "net": "x", "post_id": None,
                                                     "title": "T", "tries": 0, "next_at": 0}]))
    line = ("X: NOT posted: X asked for a security check (“locked”). Someone has to complete that check once in my "
            "Edge window on the laptop; retrying before that won't help")
    said = blog.retry_due_shares(ctx, now=10, share=lambda c, u, t, nets, sh: [line])
    assert said and "complete that check" in said[0]
    assert json.loads(ctx.memory.kv_get(blog.SHARE_RETRY, "[]")) == []
