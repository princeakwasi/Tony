"""Fixes for the 30 Nov problem report: broken self-written skills are caught at creation and quarantined at runtime;
the Blogger earnings loop is replaced with a clear pointer to the AdSense tool; search/video fail gracefully."""
import json
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillError
from jarvis.skills.custom import quarantine, validate_skill_source
from jarvis.skills.meta import _missing_imports


# ---- root cause: create_skill no longer saves a skill that imports a nonexistent module -----------------------------

def test_bad_submodule_import_is_caught_at_creation():
    code = ("from jarvis.skills.base import Skill\nimport jarvis.tools\n"
            "class X(Skill):\n    name='x'\n    description='d'\n    parameters={}\n    def run(self):\n        return 'hi'\n")
    assert "jarvis.tools" in _missing_imports(code)                 # would have blocked auto_fix_issues_skill
    assert _missing_imports("import os\nfrom jarvis.skills.base import Skill\n") == []   # real imports still pass


def test_quarantine_moves_a_broken_skill_out_of_the_load_path(tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    bad = d / "fix_blog_issues.py"
    bad.write_text("x = 1\n")
    where = quarantine(str(bad), "AttributeError: no run_tool")
    assert where and not bad.exists()
    assert (d / "_disabled").is_dir() and list((d / "_disabled").glob("fix_blog_issues-*.py"))


# ---- a self-written skill that crashes at runtime is disabled, not failed forever ----------------------------------

def test_a_crashing_custom_skill_is_quarantined_and_removed(memory, embedder, tmp_path):
    cdir = tmp_path / "skills"
    cdir.mkdir()
    skill_file = cdir / "fixer.py"
    skill_file.write_text("broken")
    llm = ScriptedLLM([call("fixer", "{}"), "That tool was faulty, so I removed it, Sir."])
    router = Router({"chat": [llm]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)

    from jarvis.skills.base import Skill
    class Fixer(Skill):
        name = "fixer"
        description = "a self-written fixer"
        parameters = {"type": "object", "properties": {}}
        def run(self, **k):
            raise AttributeError("'Fixer' object has no attribute 'run_tool'")
    inst = Fixer(SkillContext(config={}, memory=memory, router=router))
    inst._custom_file = str(skill_file)
    reg.add([inst])
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1}}, router, reg, memory,
                              lambda d: True, learn=False)
    agent.run("fix the blog")
    tool_msg = next(m["content"] for m in llm.calls[1]["messages"] if m.get("role") == "tool")
    assert "broken" in tool_msg and "disabled it" in tool_msg
    assert "fixer" not in reg.skills and not skill_file.exists()     # removed this session and moved aside on disk


# ---- the Blogger earnings loop -> a clear pointer to the AdSense tool, no browsing --------------------------------

def test_earnings_page_points_to_adsense_tool_instead_of_looping(memory):
    from jarvis.skills.blogger_site import BloggerPage
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "123"}, "browser": {"mode": "edge"}}, memory=memory)
    opened = []
    ctx._browser = SimpleNamespace(open_in_tab=lambda *a, **k: opened.append(a) or {})
    out = BloggerPage(ctx).run(page="earnings")
    assert "adsense_earnings" in out and "redirect" in out and opened == []   # never touched the browser


def test_blogger_report_default_sections_skip_earnings():
    from jarvis.skills import blogger_site
    assert "earnings" not in blogger_site.REPORT_PAGES and "stats" in blogger_site.REPORT_PAGES


# ---- search and video fail softly, not as a crash ------------------------------------------------------------------

def test_web_search_rate_limited_returns_a_soft_message_not_error(memory, monkeypatch):
    from jarvis.skills.web import WebSearch
    import jarvis.skills.web as web
    class DDGS:
        def text(self, q, max_results=5):
            raise RuntimeError("No results found. Try again later.")
    monkeypatch.setitem(__import__("sys").modules, "ddgs", SimpleNamespace(DDGS=DDGS))
    monkeypatch.setattr(web, "DDGS", DDGS, raising=False)
    out = WebSearch(SkillContext(config={}, memory=memory)).run(query="trending news worldwide today")
    assert not out.startswith("ERROR") and "couldn't get web results" in out and "fetch_page" in out


def test_make_video_blocked_library_is_a_clear_message(memory, monkeypatch):
    from jarvis.skills.video import MakeVideo
    def boom(*a, **k):
        raise ImportError("DLL load failed while importing _imagingft: An Application Control policy has blocked this file.")
    monkeypatch.setattr("jarvis.video_maker.make_video", boom)
    with pytest.raises(SkillError) as e:
        MakeVideo(SkillContext(config={}, memory=memory, router=SimpleNamespace(chains={}))).run(topic="x")
    assert "Windows is blocking" in str(e.value) and "Pillow" in str(e.value)


def test_blog_draft_batch_accepts_more_topics():
    from jarvis.skills.blog import BlogDraftBatch
    props = BlogDraftBatch.parameters["properties"]
    assert props["topics"]["maxItems"] >= 8 and props["count"]["maximum"] >= 8


# ---- browser reconnect now retries with backoff (the biggest error cluster in the report) --------------------------

def test_reconnect_retries_several_times_before_giving_up(tmp_path, monkeypatch):
    from jarvis.integrations.browser import Browser, BrowserError
    import jarvis.integrations.browser as br
    attempts = {"n": 0}

    class B(Browser):
        def __init__(self):
            super().__init__(tmp_path / "p", mode="edge")
            self._sleep = lambda s: None
            self.resets = 0

        def reset(self):
            self.resets += 1

        def _call_once(self, fn, timeout):
            attempts["n"] += 1
            if attempts["n"] <= 3:                 # first call + 2 reconnect tries fail as lost-connection
                raise BrowserError("Connection closed while reading from the driver")
            return "page read"                     # the 3rd reconnect attempt succeeds

    b = B()
    assert b._call(lambda p: p) == "page read" and attempts["n"] == 4 and b.reconnected


def test_reconnect_gives_up_with_a_clear_message(tmp_path):
    from jarvis.integrations.browser import Browser, BrowserError
    import pytest as _pytest

    class B(Browser):
        def __init__(self):
            super().__init__(tmp_path / "p", mode="edge")
            self._sleep = lambda s: None

        def reset(self):
            pass

        def _call_once(self, fn, timeout):
            raise BrowserError("BrowserType.connect_over_cdp: Timeout 30000ms exceeded")

    with _pytest.raises(BrowserError) as e:
        B()._call(lambda p: p)
    assert "didn't fix it after several tries" in str(e.value) and "restarts my own Edge window" in str(e.value)
    assert "close every" not in str(e.value)                 # Tony's to fix, never handed to the user


# ---- 'clicking New post by mistake' — a target with 'post' must not hit the New-post button --------------------------

def test_new_post_button_is_not_clicked_by_mistake():
    from jarvis import blogger_map as bm
    els = [[1, "button", "New post", ""], [2, "link", "Posts", "/blog/posts/1"],
           [3, "link", "My holiday post", "/blog/post/edit/1/9"], [4, "button", "Published (35)", ""]]
    # things that used to fuzzy-match 'New post' now resolve to a real target or to nothing (honest), never New post
    assert bm.match_control(els, "post") == ("2", "Posts")
    assert bm.match_control(els, "posts") == ("2", "Posts")
    assert bm.match_control(els, "my post") == ("3", "My holiday post")
    assert bm.match_control(els, "open my latest post") is None        # not found, rather than opening the editor
    assert bm.match_control(els, "published") == ("4", "Published (35)")
    # only the USER's explicit request may click it (may_create on their message), never the model naming it
    assert bm.match_control(els, "New post") is None
    assert bm.match_control(els, "New post", allow_create=True) == ("1", "New post")
    assert bm.is_create_control("New post") and bm.is_create_control("+ New") and not bm.is_create_control("Posts")


def test_blogger_page_reports_instead_of_clicking_new_post(memory, monkeypatch):
    import jarvis.skills.blogger_site as site
    from jarvis.skills.blogger_site import BloggerPage
    from jarvis.skills.base import SkillError
    monkeypatch.setattr(site, "_sleep", lambda s: None)
    BID = "1"
    clicks = []

    class B:
        def open_in_tab(self, url, reuse="", front=True, wait_ms=0):
            self.cur = {"url": f"https://www.blogger.com/blog/posts/{BID}", "title": "Posts",
                        "text": "All (40)", "elements": [[1, "button", "New post", ""], [2, "button", "Drafts (5)", ""]]}
            return self.cur
        def read(self):
            return self.cur
        def click(self, n):
            clicks.append(n)
            return self.cur
        def screenshot(self, path):
            open(path, "wb").write(b"PNG")
    ctx = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                              "python": {"workdir": "/tmp/tw"}}, memory=memory)
    ctx._browser = B()
    import jarvis.blogger_map as bm
    bm.save(memory, {"blog_id": BID, "pages": {"posts": {"url": f"https://www.blogger.com/blog/posts/{BID}",
                                                         "aka": "", "title": "Posts"}}})
    with pytest.raises(SkillError) as e:
        BloggerPage(ctx).run(page="posts", click=["the post"])         # 'the post' must NOT click 'New post'
    assert "no button or link called 'the post'" in str(e.value) and clicks == []


# ---- empty untitled drafts: cleaned automatically (no repeated approval), never one being written ------------------

def _draft(id, title, content, mins_ago):
    import datetime as dt
    ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=mins_ago)).isoformat().replace("+00:00", "Z")
    return {"id": id, "title": title, "content": content, "updated": ts}


def test_empty_drafts_cleanup_is_safe_auto_and_respects_an_age_margin(memory, monkeypatch):
    from jarvis import repair
    from jarvis.skills import SkillContext
    items = [_draft("1", "", "<p><br></p>", 120),          # empty, 2h old   -> clean
             _draft("2", "(Untitled)", "", 90),            # empty, 90m old  -> clean
             _draft("3", "", "", 5),                       # empty but 5m old -> being written, LEAVE
             _draft("4", "Real story", "lots of text", 200)]  # real draft     -> leave
    deleted = []
    def api(ctx, method, path, **kw):
        if method == "DELETE":
            deleted.append(path)
            items[:] = [i for i in items if f"/posts/{i['id']}" != path]
            return {}
        return {"items": list(items)}
    monkeypatch.setattr("jarvis.skills.blog.blogger_request", api)
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "B"}}, memory=memory)
    [p] = repair._empty_drafts(SimpleNamespace(cfg=ctx.config), ctx)
    assert p.safe is True and "2 empty" in p.what          # only the two idle-over-an-hour ones
    res = repair.fix([p])
    assert res[0]["ok"] and deleted == ["/posts/1", "/posts/2"]   # #3 (fresh) and #4 (real) untouched


def test_tony_never_saves_an_empty_draft(memory):
    from jarvis.skills.blog import save_blogger_draft
    from jarvis.skills.base import SkillError
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "B"}}, memory=memory)
    for title, html in [("", ""), ("", "<p></p>"), ("  ", "&nbsp;")]:
        with pytest.raises(SkillError, match="empty draft"):
            save_blogger_draft(ctx, title, html, [])
