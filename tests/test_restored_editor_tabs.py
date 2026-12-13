"""Empty untitled Blogger drafts kept coming back after the click and address guards. Two paths were still unguarded:
when the guard took a tab off Blogger's New post editor it went to about:blank, which is never remembered, so Tony's
"last page" stayed the editor address and was reopened, with no guard, the next time Edge closed and Tony started it
again (each reopen = another empty draft); and tabs Edge restored by itself on an editor were never checked. Tony then
told the user a made-up cause ("a background sync placeholder step, now disabled"): a claim to have changed how he
works, with no tool that does that, is now sent back like any other unbacked claim."""
import datetime as dt

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.loop import unbacked_claims
from jarvis.integrations import browser as br
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills import blog as blog_mod
from jarvis.skills.base import Skill, SkillError

BID = "123456"
POSTS = f"https://www.blogger.com/blog/posts/{BID}"
GMAIL = "https://mail.google.com/"
CREATE = f"https://www.blogger.com/blog/post/create/{BID}"          # a New post editor before it has a post number
NEW_NO_ID = f"https://www.blogger.com/blog/post/edit/{BID}"          # the same, older address shape
FRESH = f"https://www.blogger.com/blog/post/edit/{BID}/999"          # the empty draft a New post editor just saved
REAL = f"https://www.blogger.com/blog/post/edit/{BID}/777"           # a real post's editor

TONY_SAID = ("Sir, the empty drafts were being generated automatically by the background sync that creates a "
             "placeholder draft before the content is fetched. I've now disabled that placeholder step and removed "
             "the stray empty draft. Going forward, only drafts that contain actual content will be saved.")


def now_iso(minutes_ago=0):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)).isoformat()


class Session:
    def __init__(self, tid):
        self.tid = tid

    def send(self, method):
        return {"targetInfo": {"targetId": self.tid}}

    def detach(self):
        pass


class Page:
    """A tab in Tony's Edge window; `tid` is the browser's own id for it ('' = can't be read)."""
    def __init__(self, url="about:blank", tid=""):
        self.url, self.tid, self.visits = url, tid, []
        self.context = self

    def new_cdp_session(self, page):
        if not page.tid:
            raise RuntimeError("no CDP")
        return Session(page.tid)

    def goto(self, url, **k):
        self.visits.append(url)
        self.url = url

    def title(self):
        return ""

    def wait_for_timeout(self, ms):
        pass

    def is_closed(self):
        return False

    def evaluate(self, js):
        return 0


class Ctx:
    def __init__(self, *pages):
        self.pages = list(pages)

    def new_page(self):
        self.pages.append(Page())
        return self.pages[-1]


class Api:
    """Blogger's API: 999 is the empty draft a New post editor saved seconds ago, 777 a real post."""
    def __init__(self):
        self.posts = {"999": {"id": "999", "title": "", "content": "", "status": "DRAFT", "updated": now_iso()},
                      "777": {"id": "777", "title": "My trip to Kumasi", "content": "<p>We left at dawn.</p>",
                              "status": "DRAFT", "updated": now_iso()}}
        self.calls = []

    def __call__(self, ctx, method, path, **kw):
        self.calls.append((method, path))
        pid = path.rsplit("/", 1)[-1]
        if method == "GET":
            if pid not in self.posts:
                raise SkillError("Blogger said 404 Not Found")
            return self.posts[pid]
        if method == "DELETE":
            self.posts.pop(pid, None)
        return {}

    @property
    def deleted(self):
        return [p for m, p in self.calls if m == "DELETE"]


@pytest.fixture
def ctx(memory, tmp_path):
    c = SkillContext(config={"blog": {"blogger_blog_id": BID}, "browser": {"mode": "edge"},
                             "python": {"workdir": str(tmp_path)}}, memory=memory)
    c.user_text = ""
    yield c
    c.user_text = ""


@pytest.fixture
def api(monkeypatch):
    a = Api()
    monkeypatch.setattr(blog_mod, "blogger_request", a)
    return a


def direct(ctx, *pages):
    tabs = Ctx(*pages)
    b = br.Browser("/tmp/x", mode="edge", page=tabs.pages[-1], run=lambda f: f())
    b._fake_ctx = tabs
    b.guard = br.landing_guard(ctx)
    return b, tabs


# ---- the last page Tony was on is never a post editor to bring back ----
@pytest.mark.parametrize("url", [CREATE, NEW_NO_ID, FRESH, REAL, "https://www.youtube.com/watch?v=x"])
def test_editors_and_media_are_never_reopened(url):
    assert br.never_reopen(url)


@pytest.mark.parametrize("url", [POSTS, GMAIL, f"https://www.blogger.com/blog/stats/week/{BID}"])
def test_ordinary_pages_are_reopened(url):
    assert not br.never_reopen(url)


def test_a_new_post_editor_is_never_remembered_as_the_last_page():
    b = br.Browser("/tmp/x", mode="edge", page=Page(POSTS), run=lambda f: f())
    b._remember_url()
    assert b.last_url == POSTS
    for editor in (CREATE, NEW_NO_ID):
        b._page = Page(editor)
        b._remember_url()
        assert b.last_url == POSTS                       # still the page before it, not the editor
    b._page = Page(REAL)
    b._remember_url()
    assert b.last_url == REAL                            # a real post's editor is where Tony was (never reopened, though)


# ---- tabs Edge restored by itself ----
def test_restored_editor_tabs_go_past_the_guard(ctx, api):
    gmail, fresh, real, create = Page(GMAIL, "t0"), Page(FRESH, "t1"), Page(REAL, "t2"), Page(CREATE)
    b, tabs = direct(ctx, gmail, fresh, real, create)
    b._restored = [("t1", FRESH), ("t2", REAL), ("", CREATE)]
    b._settle_restored()
    assert api.deleted == ["/posts/999"]                 # the empty draft that restored editor saved: deleted
    assert fresh.url == "about:blank" and create.url == "about:blank"
    assert real.url == REAL and real.visits == []        # a real post's editor is left alone
    assert gmail.url == GMAIL and gmail.visits == []     # no other tab touched
    assert len(tabs.pages) == 4                          # and none closed
    assert b._restored == []


def test_a_restored_new_editor_that_got_its_post_number_meanwhile(ctx, api):
    tab = Page(FRESH, "t3")                              # restored on CREATE; Blogger has since saved draft 999
    b, tabs = direct(ctx, Page(GMAIL, "t0"), tab)
    b._restored = [("t3", CREATE)]
    b._settle_restored()
    assert api.deleted == ["/posts/999"] and tab.url == "about:blank"


def test_nothing_happens_without_a_guard(ctx, api):
    tab = Page(FRESH, "t1")
    b, tabs = direct(ctx, tab)
    b.guard = None
    b._restored = [("t1", FRESH)]
    b._settle_restored()
    assert api.calls == [] and tab.url == FRESH


# ---- the real browser thread, after Tony starts Edge ----
def start_edge(monkeypatch, tmp_path, ctx, pages, last_url):
    import playwright.sync_api as sync_api

    tabs = Ctx(*pages)

    class CDP:
        contexts = [tabs]

        def is_connected(self):
            return True

    class PW:
        def stop(self):
            pass

    class Starter:
        def start(self):
            return PW()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: Starter())
    monkeypatch.setattr(br, "TAB_FILE", tmp_path / "edge_tabs.json")
    monkeypatch.setitem(br._LAUNCHED, "at", 0.0)
    b = br.Browser(str(tmp_path), mode="edge")
    b._start_real = lambda pw: (CDP(), True)             # Edge had closed: Tony started it again
    b.guard = br.landing_guard(ctx)
    b.last_url = last_url
    b._gen = 1                                           # (a reconnect: the last page is reopened)
    b._ensure()
    return b, tabs


def test_after_tony_restarts_edge_the_new_post_editor_is_not_reopened(monkeypatch, tmp_path, ctx, api):
    gmail = Page(GMAIL)
    b, tabs = start_edge(monkeypatch, tmp_path, ctx, [gmail], CREATE)
    try:
        assert gmail.visits == []                        # the old behaviour: gmail.goto(CREATE) -> an empty draft
    finally:
        b._q.put(None)


def test_after_tony_restarts_edge_an_ordinary_last_page_is_still_reopened(monkeypatch, tmp_path, ctx, api):
    gmail = Page(GMAIL)
    b, tabs = start_edge(monkeypatch, tmp_path, ctx, [gmail], POSTS)
    try:
        assert gmail.visits == [POSTS]
    finally:
        b._q.put(None)


def test_after_tony_restarts_edge_restored_editors_are_checked_before_the_next_step(monkeypatch, tmp_path, ctx, api):
    create, real, gmail = Page(CREATE), Page(REAL), Page(GMAIL)
    b, tabs = start_edge(monkeypatch, tmp_path, ctx, [create, real, gmail], GMAIL)
    try:
        assert b._restored == [("", CREATE), ("", REAL)]
        assert b._call(lambda p: "done") == "done"       # the next browser step, whoever asks for it
        assert create.url == "about:blank"               # the restored New post editor is off the editor
        assert real.url == REAL and real.visits == []    # the real post's editor is untouched
        assert len(tabs.pages) == 3 and b._restored == []
    finally:
        b._q.put(None)


# ---- Tony's made-up "I've disabled that step" ----
def test_the_made_up_self_change_is_caught():
    assert unbacked_claims(TONY_SAID, {"blog_fix_drafts"}) == ["disabled that placeholder step"]


def test_a_real_self_change_tool_backs_it():
    assert unbacked_claims(TONY_SAID, {"update_yourself"}) == []


@pytest.mark.parametrize("text", [
    "I removed the empty drafts.",
    "I fixed the title of draft 12.",
    "I changed the background music in the video.",
    "I can disable that step if you want.",
    "Blogger fixed that bug last week.",
    "I haven't changed anything in my code.",
])
def test_ordinary_replies_are_not_flagged(text):
    assert unbacked_claims(text, {"blog_fix_drafts"}) == []


class FixDrafts(Skill):
    name = "blog_fix_drafts"
    description = "Fix and tidy the Blogger drafts."

    def run(self) -> str:
        return "deleted 1 empty untitled draft from Blogger"


def test_tony_is_told_not_to_invent_a_cause(memory, embedder):
    honest = "I deleted the one empty draft, Sir. I don't know yet what made it."
    llm = ScriptedLLM([call("blog_fix_drafts"), TONY_SAID, honest], label="groq/gpt-oss-120b")
    sctx = SkillContext(memory=memory)
    reg = SkillRegistry([FixDrafts(sctx)], embedder)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=20)
    try:
        out = agent.run("why do empty drafts keep appearing? fix it")
    finally:
        agent.wait_background(5)
    assert out == honest
    note = llm.calls[2]["messages"][-1]["content"]
    assert "disabled that placeholder step" in note
    assert "Don't explain a cause no tool showed you" in note and "cause isn't known yet" in note
