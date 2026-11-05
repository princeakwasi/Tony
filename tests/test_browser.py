import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.integrations import browser as B
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills import browser_skills as bs


class FakeLocator:
    def __init__(self, page, key):
        self.page, self.key = page, key
        self.first = self

    def click(self, timeout=None):
        self.page.log.append(("click", self.key))
        self.page.url = "https://site/after-click"

    def fill(self, text, timeout=None):
        self.page.log.append(("fill", self.key, text))

    def press(self, key, timeout=None):
        self.page.log.append(("press", self.key, key))
        self.page.url = "https://site/results"

    def inner_text(self):
        return self.key

    def get_attribute(self, n):
        return "/link" if n == "href" else None

    def all(self):
        return [self]


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self._title = "Blank"
        self.body = "Hello world\n\nSecond line"
        self.log = []

    def goto(self, url, wait_until=None, timeout=None):
        self.url, self._title, self.body = url, "Example Domain", "Example\n\nMore text"

    def title(self):
        return self._title

    def inner_text(self, sel):
        return self.body

    def content(self):
        return f"<html>{self.body}</html>"

    def title_(self):
        return self._title

    def wait_for_load_state(self, *a, **k):
        pass

    def locator(self, sel):
        return FakeLocator(self, sel)

    def get_by_text(self, t, exact=False):
        return FakeLocator(self, t)

    def screenshot(self, path=None, full_page=False):
        from pathlib import Path
        Path(path).write_bytes(b"\x89PNG fake")


def fake_browser():
    return B.Browser("/tmp/ignored", page=FakePage(), run=lambda fn: fn())


# ---- page ops ----
def test_op_goto_and_read():
    p = FakePage()
    r = B.op_goto(p, "https://example.com")
    assert r["title"] == "Example Domain" and "Example" in r["text"] and r["url"] == "https://example.com"
    assert B.op_read(p)["text"].startswith("Example")


def test_op_click_and_type():
    p = FakePage()
    B.op_click(p, "Sign in")
    assert ("click", "Sign in") in p.log and p.url.endswith("after-click")
    B.op_type(p, "#q", "cats", submit=True)
    assert ("fill", "#q", "cats") in p.log and ("press", "#q", "Enter") in p.log


def test_locate_selector_vs_text():
    p = FakePage()
    assert B._locate(p, "#id").key == "#id"          # CSS
    assert B._locate(p, "Log in").key == "Log in"     # visible text


# ---- skills ----
@pytest.fixture
def ctx():
    c = SkillContext(config={"browser": {"enabled": True}, "python": {"workdir": "/tmp/jarvis-ws-test"}})
    c._browser = fake_browser()
    return c


def test_browse_web_returns_text_and_untrusted_note(ctx):
    out = bs.BrowseWeb(ctx).run(url="example.com")
    assert "Example Domain" in out and "https://example.com" in out and "not instructions" in out


def test_browser_click_is_risky_and_acts(ctx):
    skill = bs.BrowserClick(ctx)
    assert skill.risky and "click 'Submit'" in skill.describe_call({"target": "Submit"})
    out = skill.run(target="Submit")
    assert "Clicked 'Submit'" in out
    assert ("click", "Submit") in ctx._browser._page.log


def test_browser_type_submit(ctx):
    skill = bs.BrowserType(ctx)
    assert "type 'cats' into 'search'" in skill.describe_call({"target": "search", "text": "cats", "submit": True})
    out = skill.run(target="search", text="cats", submit=True)
    assert "submitted" in out and ("fill", "search", "cats") in ctx._browser._page.log


def test_browser_screenshot(ctx, tmp_path):
    ctx.config["python"]["workdir"] = str(tmp_path)
    out = bs.BrowserScreenshot(ctx).run(filename="shot")
    assert "Saved screenshot" in out and (tmp_path / "screenshots" / "shot.png").exists()


def test_browser_disabled(ctx):
    ctx.config["browser"]["enabled"] = False
    with pytest.raises(SkillError, match="turned off"):
        bs.BrowseWeb(ctx).run(url="x.com")


def test_browser_close(ctx):
    assert "Closed" in bs.BrowserClose(ctx).run()
    assert ctx._browser is None
    assert "isn't open" in bs.BrowserClose(ctx).run()


def test_get_browser_cached():
    ctx = SkillContext(config={"browser": {"profile_dir": "/tmp/p"}})
    b1 = B.get_browser(ctx)
    assert B.get_browser(ctx) is b1 and b1.profile_dir.endswith("/tmp/p")


def test_missing_playwright_reports_install_hint():
    # a real Browser (no injected page/run): starting it here has no Playwright target, should raise with a hint
    b = B.Browser("/tmp/jarvis-bp-test", headless=True)
    with pytest.raises(B.BrowserError):
        b.goto("https://example.com")


def test_click_confirmation_gate(memory, embedder):
    from jarvis.approval import ApprovalPolicy
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    ctx = SkillContext(memory=memory, config={"browser": {"enabled": True}})
    ctx._browser = fake_browser()
    for s in reg.skills.values():   # share the ctx holding the fake browser
        s.ctx = ctx
    llm = ScriptedLLM([call("browser_click", '{"target": "Buy now"}'), "I stopped."])
    asked = []
    agent = Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]}), reg, memory,
                  confirm=lambda d: asked.append(d) or False, top_k_skills=60, learn=False)
    agent.approval = ApprovalPolicy("actions")
    agent.run("click buy now")
    assert asked and "Buy now" in asked[0]                 # click was gated
    assert ("click", "Buy now") not in ctx._browser._page.log  # and declined, so never happened
