import pytest

from jarvis.integrations import browser as br


class Page:
    def __init__(self, title, url):
        self._t, self.url, self.front = title, url, False

    def title(self):
        return self._t

    def bring_to_front(self):
        self.front = True

    def inner_text(self, sel):
        return f"text of {self._t}"

    def goto(self, url, **k):
        self.url, self._t = url, "New page"

    def is_closed(self):
        return False


class Ctx:
    def __init__(self):
        self.pages = [Page("Inbox - Gmail", "https://mail.google.com/"), Page("YouTube", "https://youtube.com/")]

    def new_page(self):
        p = Page("", "about:blank")
        self.pages.append(p)
        return p


def edge_browser():
    ctx = Ctx()
    b = br.Browser("/tmp/x", mode="edge", page=ctx.pages[-1], run=lambda f: f())
    b._fake_ctx = ctx
    return b, ctx


def test_lists_and_switches_tabs():
    b, ctx = edge_browser()
    assert b.tabs() == [{"n": 1, "title": "Inbox - Gmail", "url": "https://mail.google.com/"},
                        {"n": 2, "title": "YouTube", "url": "https://youtube.com/"}]
    r = b.switch("gmail")
    assert r["n"] == 1 and "Inbox" in r["text"] and ctx.pages[0].front
    assert b.switch("2")["title"] == "YouTube"
    with pytest.raises(br.BrowserError, match="Open tabs: 1. Inbox - Gmail; 2. YouTube"):
        b.switch("bank")


def test_edge_mode_opens_pages_in_a_new_tab_never_over_yours():
    b, ctx = edge_browser()
    b.goto("https://example.com")
    assert len(ctx.pages) == 3 and ctx.pages[0].url == "https://mail.google.com/" and ctx.pages[2].url == "https://example.com"


def test_mode_and_config():
    assert br.Browser("/tmp/x", mode="edge").mode == "edge"
    assert br.Browser("/tmp/x").mode == "private"

    class C:
        config = {"browser": {"mode": "edge", "debug_port": 9333, "edge_profile_dir": "~/.jarvis/edge-profile"}}
    b = br.get_browser(C())
    assert b.mode == "edge" and b.port == 9333 and b.profile_dir.endswith("edge-profile")


def test_click_and_type_need_approval():
    from jarvis.skills.browser_skills import BrowserClick, BrowserTabs, BrowserType
    assert BrowserClick.risky and BrowserType.risky and not getattr(BrowserTabs, "risky", False)


def test_targets_by_number_and_numbered_listing():
    from jarvis.skills.browser_skills import show
    for t in ("12", "#12", "[12]", " no. 12", "number 12"):
        assert br._numbered(t) == "12", t
    assert br._numbered("Search") is None and br._numbered("#main") is None

    class P:
        def __init__(self):
            self.seen = []

        def locator(self, sel):
            self.seen.append(sel)
            return type("L", (), {"first": sel})()
    p = P()
    assert br._locate(p, "7") == '[data-tony-id="7"]' and br._locate_field(p, "#3") == '[data-tony-id="3"]'
    out = show({"title": "Shop", "url": "u", "text": "hello", "elements": [[1, "box", "Search phones", ""],
                                                                            [2, "link", "Deals", "deals.html"]]})
    assert "[1] box: Search phones" in out and "[2] link: Deals -> deals.html" in out and "by NUMBER" in out


def test_browsing_gets_more_steps(memory, embedder):
    import json as _json

    from conftest import ScriptedLLM, call
    from jarvis import channels
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillContext, SkillRegistry
    steps = [call("browser_scroll", _json.dumps({"direction": "down"}), id=f"c{i}") for i in range(9)] + ["Found it."]
    llm = ScriptedLLM(steps)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["browser_scroll"].run = lambda direction="down": "Scrolled."
    a = Agent.from_config({"agent": {"max_steps": 6, "resume_hours": 0}}, router, reg, memory, channels.confirm, learn=False)
    assert a.run("find the delivery price on that page") == "Found it."     # 9 browsing steps fit; plain tasks stop at 6


def test_a_failed_start_lets_go_of_playwright(monkeypatch, tmp_path):
    # Edge couldn't be reached: the Playwright driver (a ~120 MB node process) must be stopped, not left running
    # until Tony restarts (each failed share or retry used to leave one behind)
    import playwright.sync_api as sync_api
    started, stopped = [], []

    class FakePW:
        class chromium:
            @staticmethod
            def connect_over_cdp(url):
                raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")

        def stop(self):
            stopped.append(1)

    class Starter:
        def start(self):
            started.append(1)
            return FakePW()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: Starter())
    monkeypatch.setattr(br, "debug_port_up", lambda port: True)
    b = br.Browser(str(tmp_path), mode="edge")
    with pytest.raises(br.BrowserError, match="ECONNREFUSED"):
        b._ensure()
    assert started == [1] and stopped == [1]


def test_letting_go_of_playwright_never_holds_up_the_error(monkeypatch, tmp_path):
    # stopping the driver can hang; the caller must hear "couldn't start" at once, not after a 60 s wait
    import threading
    import time
    import playwright.sync_api as sync_api
    release = threading.Event()

    class FakePW:
        class chromium:
            @staticmethod
            def connect_over_cdp(url):
                raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")

        def stop(self):
            release.wait(30)

    class Starter:
        def start(self):
            return FakePW()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: Starter())
    monkeypatch.setattr(br, "debug_port_up", lambda port: True)
    b = br.Browser(str(tmp_path), mode="edge")
    t0 = time.monotonic()
    try:
        with pytest.raises(br.BrowserError, match="ECONNREFUSED"):
            b._ensure()
        assert time.monotonic() - t0 < 5
    finally:
        release.set()


def test_after_a_reconnect_the_tab_tony_was_on_is_used_not_a_blank_one():
    b = br.Browser("/tmp/x", mode="edge")
    stats = Page("Stats", "https://www.blogger.com/blog/stats/week/1")
    pages = [Page("Inbox - Gmail", "https://mail.google.com/"), stats, Page("", "about:blank")]
    b.last_url = stats.url
    assert b._best_page(pages) is stats
    b.last_url = ""
    assert b._best_page(pages).url == stats.url              # the last real page, never the blank tab
    assert b._best_page([Page("", "about:blank")]).url == "about:blank"
    assert b._best_page([]) is None


def test_read_tab_reads_and_keeps_the_tab_on_that_page(monkeypatch):
    b, ctx = edge_browser()
    monkeypatch.setattr(br, "op_read", lambda p: {"url": p.url, "title": p.title()})
    r = b.read_tab("https://youtube.com")
    assert r["title"] == "YouTube" and b._page is ctx.pages[1]
    with pytest.raises(br.BrowserError, match="no tab is on"):
        b.read_tab("https://www.blogger.com/")
