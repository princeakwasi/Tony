"""'Keep an eye on the earnings page and tell me when AdSense approves it': Tony watches the page, tells the user the
moment it happens (with the page's own words and a picture), never on a made-up quote, and only one tab is used."""
import json

import pytest

from conftest import ScriptedLLM, call
from jarvis import blogger_map as bm
from jarvis import channels, watchers
from jarvis.agent import Agent
from jarvis.agent.loop import WATCH_ASK, hands_back
from jarvis.integrations import browser as br
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillError
from jarvis.skills.watch_skill import WatchPage

BID = "123456"
ADSENSE = "https://adsense.google.com"                                   # where approval status lives now
COMMENTS = f"https://www.blogger.com/blog/comments/published/{BID}"       # a real Blogger section (not earnings)
REVIEW = "Your site is being reviewed by AdSense. This can take a few days."
APPROVED = "Your AdSense account is approved. Ads are now showing on your blog."


class FakeBrowser:
    def __init__(self, text=REVIEW, login=False, land=None):
        self.text, self.login, self.land, self.opened, self.shots = text, login, land, [], []

    def open_in_tab(self, url, reuse="", front=True, wait_ms=0):
        self.opened.append((url, front))
        return {"url": self.land or url, "title": "Earnings", "text": self.text, "login": self.login, "elements": []}

    def screenshot_tab(self, prefix, path):
        open(path, "wb").write(b"PNG")
        self.shots.append(prefix)
        return path


def router_saying(*replies):
    return Router({"chat": [ScriptedLLM([])], "utility": [ScriptedLLM([json.dumps(r) for r in replies])]})


@pytest.fixture
def ctx(memory, tmp_path):
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    return c


def test_start_reads_the_page_now_and_saves_the_watch(ctx):
    ctx._browser = FakeBrowser()
    ctx.router = router_saying({"met": "no", "evidence": "", "status": "Your site is being reviewed by AdSense."})
    out = WatchPage(ctx).run(page="the earnings page", until="AdSense approves the blog", every_hours=3)
    assert ctx._browser.opened == [(ADSENSE, False)]              # the AdSense site, in the background (never Blogger's /earnings)
    assert "Right now it says: “Your site is being reviewed by AdSense.”" in out and "every 3 hours" in out
    rows = watchers.load(ctx.memory)
    assert len(rows) == 1 and rows[0]["url"] == ADSENSE and rows[0]["last_status"].startswith("Your site is being")


def test_tells_the_user_with_words_and_picture_when_approved(ctx, monkeypatch):
    ctx._browser = FakeBrowser()
    ctx.router = router_saying({"met": "no", "evidence": "", "status": "Your site is being reviewed by AdSense."},
                               {"met": "yes", "evidence": "Your AdSense account is approved.", "status": ""})
    WatchPage(ctx).run(page="earnings", until="AdSense approves the blog", call_me=True)
    ctx._browser.text = APPROVED
    monkeypatch.setattr(watchers, "_clock", lambda: 10 ** 12)    # later: the watch is due
    said, photos, calls = [], [], []
    assert watchers.run_due(ctx, said.append, lambda p, c: photos.append(c), calls.append) == 1
    assert "has happened" in said[0] and "“Your AdSense account is approved.”" in said[0]
    assert photos and calls and watchers.load(ctx.memory) == []            # done: not watched any more


def test_a_made_up_approval_never_triggers_a_message(ctx, monkeypatch):
    ctx._browser = FakeBrowser()
    ctx.router = router_saying({"met": "no", "evidence": "", "status": REVIEW.split(".")[0] + "."},
                               {"met": "yes", "evidence": "Congratulations, you are approved!", "status": ""})
    WatchPage(ctx).run(page="earnings", until="AdSense approves the blog")
    monkeypatch.setattr(watchers, "_clock", lambda: 10 ** 12)
    said = []
    watchers.run_due(ctx, said.append)
    assert said == [] and len(watchers.load(ctx.memory)) == 1             # still watching


def test_a_status_change_is_reported(ctx, monkeypatch):
    ctx._browser = FakeBrowser()
    ctx.router = router_saying({"met": "no", "evidence": "", "status": "Your site is being reviewed by AdSense."},
                               {"met": "no", "evidence": "", "status": "Your site needs attention."})
    WatchPage(ctx).run(page="earnings", until="AdSense approves the blog")
    ctx._browser.text = "Your site needs attention. Fix the issues and request a review."
    monkeypatch.setattr(watchers, "_clock", lambda: 10 ** 12)
    said = []
    watchers.run_due(ctx, said.append)
    assert "now it says “Your site needs attention.”" in said[0]


def test_sign_in_is_said_once_not_every_check(ctx, monkeypatch):
    ctx._browser = FakeBrowser(login=True)
    out = WatchPage(ctx).run(page="earnings", until="AdSense approves the blog")
    assert "asks me to sign in" in out
    said, t = [], [10 ** 12]
    monkeypatch.setattr(watchers, "_clock", lambda: t[0])
    watchers.run_due(ctx, said.append)
    t[0] += 10 ** 6
    watchers.run_due(ctx, said.append)
    assert len(said) == 1 and "sign in" in said[0]


def test_wrong_page_is_never_judged(ctx):
    ctx._browser = FakeBrowser(land=f"https://www.blogger.com/blog/post/edit/{BID}/99")
    out = WatchPage(ctx).run(page="the comments page", until="a new comment arrives")   # a Blogger section that redirects to the editor
    assert "first look failed" in out and "instead of the page" in out


def test_list_and_stop(ctx):
    ctx._browser = FakeBrowser()
    ctx.router = router_saying({"met": "no", "evidence": "", "status": ""})
    WatchPage(ctx).run(page="earnings", until="AdSense approves the blog")
    assert "AdSense approves the blog" in WatchPage(ctx).run(action="list")
    assert "Stopped watching" in WatchPage(ctx).run(action="stop", which="adsense")
    assert watchers.load(ctx.memory) == []


def test_requests_and_hand_backs_recognised():
    assert WATCH_ASK.search("Tony keep an eye on the earnings page and let me know when Adsence approve it")
    assert WATCH_ASK.search("tell me when my exam results are out")
    assert not WATCH_ASK.search("remind me to call mum at 5pm")
    assert hands_back("There is no “Earnings” button on this page, Sir. Let me know how you’d like to proceed.")


def test_agent_starts_a_watch_instead_of_looking_once(memory, embedder, tmp_path):
    llm = ScriptedLLM(["The earnings page shows the post editor. Let me know how you'd like to proceed.",
                       call("watch_page", json.dumps({"page": "the earnings page", "until": "AdSense approves it"})),
                       "I'm watching the earnings page and will tell you when AdSense approves it."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"met": "no", "evidence": "", "status": ""}']
                                                            + ['{"facts": []}'] * 5)]})
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory, router=router)
    c._browser = FakeBrowser()
    reg = SkillRegistry.discover(c, embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1}}, router, reg, memory,
                              lambda d: True, learn=False)
    out = agent.run("Tony keep an eye on the earnings page and let me know when Adsence approve it")
    assert "watching" in out and len(watchers.load(memory)) == 1


# ---- the browser: one reused tab, background looks leave the current tab alone ----------------------------------

class Page:
    def __init__(self, url):
        self.url, self.front = url, False

    def title(self):
        return "t"

    def bring_to_front(self):
        self.front = True

    def inner_text(self, sel):
        return "text"

    def goto(self, url, **k):
        self.url = url

    def is_closed(self):
        return False

    def wait_for_timeout(self, ms):
        pass

    def screenshot(self, path, full_page=False):
        open(path, "wb").write(b"PNG")


class Ctx:
    def __init__(self, *urls):
        self.pages = [Page(u) for u in urls]

    def new_page(self):
        self.pages.append(Page("about:blank"))
        return self.pages[-1]


def test_open_in_tab_reuses_tonys_tab_and_never_an_editor(tmp_path):
    ctx = Ctx("https://mail.google.com/", f"https://www.blogger.com/blog/post/edit/{BID}/5")
    b = br.Browser("/tmp/x", mode="edge", page=ctx.pages[0], run=lambda f: f())
    b._fake_ctx = ctx
    b.open_in_tab(f"https://www.blogger.com/blog/stats/week/{BID}", reuse="https://www.blogger.com/blog/")
    b.open_in_tab(COMMENTS, reuse="https://www.blogger.com/blog/")
    assert len(ctx.pages) == 3 and ctx.pages[2].url == COMMENTS             # one new tab, reused
    assert ctx.pages[1].url.endswith("/post/edit/123456/5")                  # the editor tab was left alone
    before = b._page
    b.open_in_tab("https://example.com/status", reuse="https://example.com/status", front=False)
    assert b._page is before                                                 # a background look
    b.screenshot_tab("https://example.com/status", str(tmp_path / "s.png"))
    assert (tmp_path / "s.png").exists()


# ---- changing a running watch: 'check AdSense every 6 hours instead' changes it, never starts a second one ----
def _running(ctx, every_hours=0.5):
    ctx._browser = FakeBrowser()
    WatchPage(ctx).run(page="AdSense", until="AdSense approves the blog", every_hours=every_hours)
    (w,) = watchers.load(ctx.memory)
    return w


def test_change_how_often_keeps_the_same_watch(ctx, monkeypatch):
    w = _running(ctx)
    monkeypatch.setattr(watchers, "_clock", lambda: 1000.0)
    out = WatchPage(ctx).run(action="change", which="adsense", every_hours=6)
    (now,) = watchers.load(ctx.memory)
    assert now["id"] == w["id"] and now["every_hours"] == 6 and now["next_at"] == 1000.0 + 6 * 3600
    assert "now checked every 6 hours" in out and "same watch" in out
    assert "every 6 hours" in watchers.describe(ctx.memory)


def test_starting_the_same_watch_again_changes_it_instead_of_doubling_it(ctx):
    w = _running(ctx)
    out = WatchPage(ctx).run(page="the earnings page", until="AdSense approves the blog", every_hours=6)
    rows = watchers.load(ctx.memory)
    assert len(rows) == 1 and rows[0]["id"] == w["id"] and rows[0]["every_hours"] == 6
    assert "already watching" in out and "every 6 hours" in out


def test_change_needs_something_to_change_and_never_guesses_which(ctx):
    _running(ctx)
    with pytest.raises(SkillError, match="every_hours"):
        WatchPage(ctx).run(action="change", which="adsense")
    WatchPage(ctx).run(page=COMMENTS, until="a new comment", every_hours=3)
    with pytest.raises(SkillError, match="more than one watch"):
        WatchPage(ctx).run(action="change", every_hours=6)
    assert sorted(r["every_hours"] for r in watchers.load(ctx.memory)) == [0.5, 3]
    assert "wasn't watching anything" in WatchPage(ctx).run(action="change", which="school", every_hours=6)


def test_minutes_and_hours_are_said_plainly(ctx):
    _running(ctx)
    assert "every 30 minutes" in watchers.describe(ctx.memory)
    assert watchers.every(1) == "every 1 hour" and watchers.every(6) == "every 6 hours"


def test_change_requests_reach_the_watch_tool():
    import re
    for said in ("check AdSense every 6 hours instead", "change it to check every 6 hours",
                 "how often are you checking the adsense page"):
        assert re.search(WatchPage.triggers, said, re.I), said
