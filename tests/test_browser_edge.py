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
