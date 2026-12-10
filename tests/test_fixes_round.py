"""Issues found after shipping: the update gate must work for a private, renamed repo (git-only 'tested' mark);
a button inside a drop-down; a page whose usual address is wrong; lessons found by meaning; a separate allowance for
checking; restarting the Telegram link."""
import subprocess
from types import SimpleNamespace

import pytest

from jarvis import blogger_map as bm
from jarvis import channels, lessons, repair, updater
from jarvis.agent import picker
from jarvis.skills import SkillContext, blogger_site
from jarvis.skills.blogger_site import BloggerPage

BID = "123456"


# ---- the update gate, with real git and no GitHub API ------------------------------------------------------------

def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    origin, laptop = tmp_path / "origin", tmp_path / "laptop"
    origin.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    _git(origin, "config", "user.email", "t@t"), _git(origin, "config", "user.name", "t")
    (origin / ".github" / "workflows").mkdir(parents=True)
    (origin / ".github" / "workflows" / "tests.yml").write_text("name: tests\n")
    (origin / "a.txt").write_text("1")
    _git(origin, "add", "-A"), _git(origin, "commit", "-q", "-m", "v1")
    _git(origin, "branch", "tested/main")                         # v1 passed its tests
    subprocess.run(["git", "clone", "-q", str(origin), str(laptop)], check=True)
    monkeypatch.setattr(updater, "tests_state", lambda root, sha, **k: "unknown")    # private repo, no token

    def push(name, tested):
        (origin / "a.txt").write_text(name)
        _git(origin, "commit", "-q", "-am", name)
        if tested:
            _git(origin, "branch", "-f", "tested/main", "HEAD")
        return _git(origin, "rev-parse", "HEAD")
    return origin, laptop, push


def test_a_tested_version_is_installed(repos):
    origin, laptop, push = repos
    v2 = push("v2", tested=True)
    res = updater.check_and_apply(laptop, "main")
    assert res["updated"] and res["new"] == v2 and updater.head(laptop) == v2


def test_a_fresh_untested_version_waits(repos):
    origin, laptop, push = repos
    v1 = updater.head(laptop)
    push("v2", tested=False)
    res = updater.check_and_apply(laptop, "main")
    assert not res["updated"] and "still running" in res["reason"] and updater.head(laptop) == v1


def test_an_old_untested_version_is_refused_but_the_newest_tested_one_is_installed(repos, monkeypatch):
    origin, laptop, push = repos
    v2 = push("v2", tested=True)
    push("v3 broken", tested=False)
    res = updater.check_and_apply(laptop, "main")
    assert res["updated"] and res["new"] == v2 and res["held_back"]            # v2 passed: take it, not v3
    monkeypatch.setattr(updater, "TESTS_WAIT", -1)                             # v3 never got its pass mark
    res = updater.check_and_apply(laptop, "main")
    assert not res["updated"] and "hasn't passed its automatic tests" in res["reason"] and updater.head(laptop) == v2


def test_the_gate_can_be_switched_off(repos):
    origin, laptop, push = repos
    v2 = push("v2", tested=False)
    assert updater.check_and_apply(laptop, "main", require_tests=False)["new"] == v2
    assert updater.settings({"updates": {"require_tests": False}})["require_tests"] is False


# ---- Blogger: a button inside a drop-down, and a page whose usual address is wrong --------------------------------

class Browser:
    def __init__(self):
        self.clicks, self.opened, self.keys, self.cur, self.menu_open = [], [], [], None, False

    def _stats(self):
        els = [[1, "menu", "Last 7 days", ""], [2, "link", "Earnings", f"/blog/monetise/{BID}"],
               [3, "link", "Posts", f"/blog/posts/{BID}"]]
        if self.menu_open:
            els += [[4, "option", "Last 30 days", ""], [5, "option", "All time", ""]]
        return {"url": f"https://www.blogger.com/blog/stats/week/{BID}", "title": "Stats", "text": self.text,
                "elements": els}

    text = "Last 7 days: 80 views"

    def open_in_tab(self, url, reuse="", front=True, wait_ms=0):
        self.opened.append(url)
        if "/stats/" in url:
            self.cur = self._stats
        elif "/monetise/" in url:
            self.cur = lambda: {"url": url, "title": "Earnings", "text": "Your site is being reviewed", "elements": []}
        else:                                                      # the guessed earnings address: Blogger shows posts
            self.cur = lambda: {"url": f"https://www.blogger.com/blog/posts/{BID}", "title": "Posts", "text": "posts",
                                "elements": []}
        return self.cur()

    def read(self):
        return self.cur()

    def click(self, n):
        self.clicks.append(n)
        if n == "1":
            self.menu_open = True
        if n == "4":
            self.menu_open, self.text = False, "Last 30 days: 410 views"
        return self.cur()

    def press(self, key):
        self.keys.append(key)
        self.menu_open = False
        return self.cur()

    def screenshot(self, path):
        open(path, "wb").write(b"PNG")


@pytest.fixture
def ctx(memory, tmp_path, monkeypatch):
    monkeypatch.setattr(channels, "send_file", lambda p, c="": "Telegram")
    monkeypatch.setattr(blogger_site, "_sleep", lambda s: None)
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    c._browser = Browser()
    return c


def test_a_choice_inside_a_drop_down_is_reached_by_opening_it(ctx):
    out = BloggerPage(ctx).run(page="stats", click=["Last 30 days"])
    assert ctx._browser.clicks == ["1", "4"] and "410 views" in out and "in the “Last 7 days” menu" in out


def test_a_missing_choice_closes_the_menu_and_says_so(ctx):
    from jarvis.skills.base import SkillError
    with pytest.raises(SkillError, match="no button or link called 'Last year'"):
        BloggerPage(ctx).run(page="stats", click=["Last year"])
    assert ctx._browser.keys == ["Escape"] and "4" not in ctx._browser.clicks


def test_earnings_points_to_the_adsense_tool_without_browsing(ctx):
    # Blogger's earnings tab redirects unreliably, so earnings now routes to adsense_earnings instead of looping
    out = BloggerPage(ctx).run(page="earnings")
    assert "adsense_earnings" in out and "redirect" in out and ctx._browser.opened == []

    # a non-earnings section whose direct address lands wrong still recovers through Blogger's own menu
    ctx._browser.opened.clear()
    r = bm.via_menu(ctx._browser, BID, "posts")
    assert r is not None and r[1].endswith(f"/blog/posts/{BID}")


def test_a_closed_menu_is_never_mistaken_for_the_choice_inside_it():
    els = [[1, "menu", "Last 7 days Last 30 days All time", ""], [2, "option", "Last 30 days", ""]]
    assert bm.match_control(els, "Last 30 days") == ("2", "Last 30 days")
    assert bm.match_control(els[:1], "Last 30 days") is None and bm.menus(els) == [("1", "Last 7 days Last 30 days All time")]


# ---- lessons by meaning, a separate allowance for checking, the Telegram link --------------------------------------

def test_a_lesson_is_found_by_meaning_when_the_words_differ(memory, monkeypatch):
    vecs = {"open my writing app on the laptop": [1.0, 0.0], "launch the program I type documents in": [0.95, 0.31],
            "what is the weather": [0.0, 1.0]}
    monkeypatch.setattr(memory.embedder, "embed_one", lambda t: vecs.get(t))
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Notepad", ["open_app"])
    assert lessons.relevant(memory, "launch the program I type documents in")[0]["correction"] == "my writing app is Notepad"
    assert lessons.relevant(memory, "what is the weather") == []


def test_checking_uses_its_own_models_when_set_up():
    assert picker._role(SimpleNamespace(chains={"utility": [1], "check": [2]}), "utility") == "check"
    assert picker._role(SimpleNamespace(chains={"utility": [1]}), "utility") == "utility"


def test_a_stopped_telegram_link_is_started_again(monkeypatch):
    from jarvis.integrations import telegram as tg
    bot = SimpleNamespace(_running=False)
    bot.start = lambda: setattr(bot, "_running", True)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setattr(tg, "CURRENT", bot)
    [p] = repair._telegram()
    assert repair.fix([p])[0]["ok"] and bot._running
