"""Facebook/X shares that time out: the share page is given time to load, and a failed share is retried by itself
(10 min, 30 min, 1 h, 2 h, 4 h) with the result told to the user, instead of the AI inventing scripts."""
import json
import time

import pytest

from jarvis.integrations import browser as br
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext
from jarvis.skills import blog


class SlowPage:
    """Facebook's share page on a slow line: the first request times out, the Post button shows a few seconds later."""

    def __init__(self, button_after=3, reach=True, login=False):
        self.url, self.polls, self.after, self.reach, self.login = "about:blank", 0, button_after, reach, login
        self.gotos = 0

    def goto(self, url, wait_until=None, timeout=None):
        self.gotos += 1
        if self.reach:
            self.url = url
        raise TimeoutError("Timeout 30000ms exceeded")

    def wait_for_timeout(self, ms):
        self.polls += 1

    def evaluate(self, js):
        return self.login


class Button:
    def __init__(self, page):
        self.page = page

    def count(self):
        return 1 if self.page.polls >= self.page.after else 0


def test_a_slow_share_page_is_waited_for():
    page = SlowPage(button_after=3)
    assert br._open_patiently(page, "https://www.facebook.com/sharer/sharer.php?u=x", Button(page), ready_s=10)
    assert page.gotos == 1


def test_a_page_that_never_comes_is_tried_twice_then_given_up():
    page = SlowPage(button_after=999, reach=False)
    assert not br._open_patiently(page, "https://x.com/intent/post?text=a", Button(page), ready_s=3)
    assert page.gotos == 2


@pytest.fixture
def ctx(memory, monkeypatch):
    c = SkillContext(config={"blog": {}}, memory=memory, router=None)
    monkeypatch.setattr("jarvis.skills.browser_skills.OpenEdgeWindow.run", lambda self, url="": "ok")
    return c


def fake_browser(monkeypatch, results):
    class B:
        def share(self, net, url, caption, title=""):
            return results.pop(0)
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda ctx: B())


def test_a_failed_share_is_queued_and_the_user_is_told_the_truth(ctx, monkeypatch):
    fake_browser(monkeypatch, [{"status": "failed", "detail": "the share page didn't finish loading"},
                               {"status": "login", "detail": "https://x.com/login"}])
    shares = {}
    lines = blog.share_from_own_accounts(ctx, "https://b.com/p", "Teaser", ["facebook", "x"], shares, post_id=4,
                                         title="Cedi falls")
    assert "NOT posted yet" in lines[0] and "try again by myself in 10 minutes" in lines[0]
    assert "aren't signed in" in lines[1]
    q = json.loads(ctx.memory.kv_get(blog.SHARE_RETRY, "[]"))
    assert [(x["net"], x["post_id"]) for x in q] == [("facebook", 4)]          # a login problem isn't retried blindly


def test_a_due_retry_that_works_is_saved_and_reported(ctx):
    pd = personal(ctx.memory)
    pid = pd.add_blog_draft(topic="t", title="Cedi falls", html="<p>x</p>", labels="[]", social="", warnings="")
    blog.queue_share_retry(ctx, "https://b.com/p", "Teaser", "facebook", pid, "Cedi falls")

    def works(c, u, t, nets, sh):
        sh[nets[0]] = "posted 14 Nov 10:00"
        return ["Facebook: posted on your own account ✅"]
    assert blog.retry_due_shares(ctx, now=time.time() + 11 * 60, share=works) == [
        "✅ Shared “Cedi falls” on your Facebook now (it hadn't gone through earlier)."]
    assert json.loads(pd.get_blog_post(pid)["shares"])["facebook"].startswith("posted")
    assert json.loads(ctx.memory.kv_get(blog.SHARE_RETRY, "[]")) == []


def test_retries_back_off_then_give_up_honestly(ctx):
    blog.queue_share_retry(ctx, "https://b.com/p", "Teaser", "x", None, "Cedi falls")
    fails = lambda c, u, t, nets, sh: ["X: NOT posted (the share page didn't finish loading)"]
    now = time.time()
    said = []
    for minutes in blog.RETRY_MINUTES:
        now += minutes * 60 + 1
        said += blog.retry_due_shares(ctx, now=now, share=fails)
    assert len(said) == 1 and "tried 6 times over 8 hours" in said[0] and "share it again" in said[0]
    assert blog.retry_due_shares(ctx, now=now + 99999, share=fails) == []      # nothing left to retry


def test_not_due_yet_does_nothing(ctx):
    blog.queue_share_retry(ctx, "https://b.com/p", "Teaser", "x", None)
    assert blog.retry_due_shares(ctx, now=time.time(), share=lambda *a: pytest.fail("too early")) == []


def test_prompt_forbids_invented_workarounds():
    from jarvis.agent.prompts import SYSTEM_PROMPT, topic_rules
    assert "Never invent technical explanations or workarounds" in SYSTEM_PROMPT
    assert "never offer scripts, clipboard or manual" in topic_rules({"share_blog_post"})
