"""Static pages on Blogger (jarvis/skills/blog_pages.py): written, approved, published, then read back before he says done."""
import types

import httpx
import pytest

from jarvis.skills import blog_pages as bp
from jarvis.skills.base import SkillContext, SkillError

ABOUT = ("# About Story Hub Entertainment\n\nStory Hub Entertainment covers music, film and television from Ghana and across "
         "Africa. " + "We write about the artists, the releases and the people behind them, and we name our sources. " * 6
         + "\n\n## Who we are\n\nA small independent team of writers who love the industry.")


class Blogger:
    """A fake Blogger: pages live in a dict; every call is logged."""
    def __init__(self, existing=()):
        self.pages = {p["id"]: dict(p) for p in existing}
        self.calls = []

    def __call__(self, ctx, method, path, **kw):
        self.calls.append((method, path, kw))
        if method == "GET" and path == "/pages":
            return {"items": list(self.pages.values())}
        if method == "POST" and path == "/pages/":
            pid = str(100 + len(self.pages))
            draft = kw.get("params", {}).get("isDraft") == "true"
            self.pages[pid] = {"id": pid, "title": kw["json"]["title"], "content": kw["json"]["content"],
                               "status": "DRAFT" if draft else "LIVE", "url": f"https://blog.example/p/{pid}.html"}
            return dict(self.pages[pid])
        if method == "GET" and path.startswith("/pages/"):
            return dict(self.pages[path.rsplit("/", 1)[1]])
        if method == "PATCH":
            pid = path.rsplit("/", 1)[1]
            self.pages[pid].update(kw["json"])
            return dict(self.pages[pid])
        raise AssertionError((method, path))


@pytest.fixture
def blogger(monkeypatch):
    b = Blogger()
    monkeypatch.setattr(bp, "blogger_request", b)
    monkeypatch.setattr(bp.httpx, "get", lambda url, **k: types.SimpleNamespace(status_code=200, text="<h1>About Story Hub Entertainment</h1>"))
    return b


def skill(blog_id="123"):
    return bp.BlogPages(SkillContext(config={"blog": {"blogger_blog_id": blog_id}}, memory=None, router=None))


def test_a_page_is_created_live_and_read_back(blogger):
    out = skill().run("create", "About Story Hub Entertainment", ABOUT)
    assert "LIVE at https://blog.example/p/100.html" in out and "opened its public address and it shows the page" in out
    assert "Layout" in out and "menu" in out                                     # it isn't in the menu by itself
    method, path, kw = blogger.calls[-2]
    assert (method, path) == ("POST", "/pages/") and kw["params"] == {} and kw["json"]["kind"] == "blogger#page"
    assert "<h2>" in kw["json"]["content"] and "<p>" in kw["json"]["content"]       # Markdown became Blogger HTML


def test_publish_false_saves_a_draft_page_nobody_can_see(blogger):
    out = skill().run("create", "Contact Us", ABOUT + "\n\nWrite to us at [your email address].", publish=False)
    assert "DRAFT page" in out and blogger.pages["100"]["status"] == "DRAFT"
    assert next(c for c in blogger.calls if c[0] == "POST")[2]["params"] == {"isDraft": "true"}


def test_blanks_never_go_live(blogger):
    with pytest.raises(SkillError, match="blanks that must not go live.*your email address"):
        skill().run("create", "Contact Us", ABOUT + "\n\nWrite to us at [your email address].")
    with pytest.raises(SkillError, match="blanks"):
        skill().run("create", "Contact Us", ABOUT + "\n\nPhone: INSERT NUMBER")
    assert not [c for c in blogger.calls if c[0] == "POST"]
    skill().run("create", "About", ABOUT + " Sources are listed as [1] and [12].")      # citations aren't blanks
    assert blogger.pages["100"]["status"] == "LIVE"


def test_thin_or_untitled_pages_are_refused(blogger):
    with pytest.raises(SkillError, match="only \\d+ words"):
        skill().run("create", "About", "We cover entertainment.")
    with pytest.raises(SkillError, match="give the page a title"):
        skill().run("create", " ", ABOUT)
    assert not blogger.calls


def test_a_page_that_exists_is_never_duplicated(monkeypatch):
    b = Blogger([{"id": "7", "title": "About  Story Hub", "status": "LIVE", "url": "https://blog.example/p/about.html"}])
    monkeypatch.setattr(bp, "blogger_request", b)
    with pytest.raises(SkillError, match="already a page.*id 7.*action='update'"):
        skill().run("create", "About Story Hub!", ABOUT)
    assert not [c for c in b.calls if c[0] == "POST"]


def test_update_changes_the_page_and_checks_it(monkeypatch):
    b = Blogger([{"id": "7", "title": "Privacy Policy", "status": "LIVE", "url": "https://blog.example/p/privacy.html"}])
    monkeypatch.setattr(bp, "blogger_request", b)
    monkeypatch.setattr(bp.httpx, "get", lambda url, **k: types.SimpleNamespace(status_code=200, text="Privacy Policy"))
    out = skill().run("update", "Privacy Policy", ABOUT, page_id="7")
    assert "updated and LIVE" in out and "<p>" in b.pages["7"]["content"]
    with pytest.raises(SkillError, match="which page"):
        skill().run("update", "x", ABOUT)
    with pytest.raises(SkillError, match="nothing to change"):
        skill().run("update", "", "", page_id="7")


def test_if_blogger_does_not_show_it_live_he_says_so(monkeypatch):
    b = Blogger()
    real = b.__call__

    def draftish(ctx, method, path, **kw):
        res = real(ctx, method, path, **kw)
        if method == "GET" and path.startswith("/pages/"):
            res["status"] = "DRAFT"
        return res
    monkeypatch.setattr(bp, "blogger_request", draftish)
    with pytest.raises(SkillError, match="shows it as DRAFT, not live"):
        skill().run("create", "About", ABOUT)


def test_an_address_that_isnt_up_yet_is_said_not_hidden(blogger, monkeypatch):
    monkeypatch.setattr(bp.httpx, "get", lambda url, **k: types.SimpleNamespace(status_code=404, text="Not found"))
    assert "answered 404" in skill().run("create", "About Us", ABOUT)

    def down(url, **k):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(bp.httpx, "get", down)
    assert "haven't been able to open its public address" in skill().run("create", "Our Team", ABOUT)


def test_list_and_the_approval_text(blogger):
    assert skill().run("list") == "The blog has no static pages yet."
    skill().run("create", "About Us", ABOUT)
    assert "About Us (live), id 100, https://blog.example/p/100.html" in skill().run("list")
    d = skill().describe_call({"action": "create", "title": "About Us", "content": ABOUT})
    assert "PUBLISH it live" in d and "About Us" in d and "Story Hub Entertainment covers" in d
    assert "DRAFT" in skill().describe_call({"action": "create", "title": "T", "content": ABOUT, "publish": False})
    assert bp.BlogPages.risky is True
    with pytest.raises(SkillError, match="which blog"):
        skill("").run("list")
