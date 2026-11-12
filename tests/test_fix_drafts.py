"""'Fix the drafts': Tony fixes them himself. A mixed draft is split into one-story drafts and removed (also from
Blogger); a drifting single-story draft is rewritten. He never hands the user files to edit."""
import json

import pytest

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, blog
from jarvis.skills.base import take_reports

DRAFT = """TITLE: {title}
META: m
LABELS: Ghana, News
SOCIAL: s
BODY:
<h2>What happened</h2><p>{lead} <a href="https://citi/x">according to Citi</a>.</p>
<h2>Why it matters</h2><p>It shapes what happens next for the people involved, and officials say more details will
follow this week as the work continues and the public is kept informed.</p>"""
SOURCE = ("the black queens beat mexico in their world cup opener while the sky train project in accra was halted by "
          "a court and kumasi airport opened a new terminal for travellers ") * 4


@pytest.fixture
def ctx(memory, tmp_path, monkeypatch):
    c = SkillContext(memory=memory, router=None,
                     config={"python": {"workdir": str(tmp_path)}, "blog": {"blogger_blog_id": "9"}})
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    calls = []
    monkeypatch.setattr(blog, "blogger_request", lambda c, method, path, **kw: calls.append((method, path)) or {})
    monkeypatch.setattr(blog, "save_blogger_draft", lambda *a, **k: pytest.fail("new drafts must stay local"))
    c.blogger_calls = calls
    return c


def mixed_draft(ctx, remote="r9"):
    pd = personal(ctx.memory)
    pid = pd.add_blog_draft(topic="Ghana trending news roundup", html="<p>Black Queens win. Sky Train halted.</p>",
                            title="Ghana Trending News Roundup: U-17 World Cup, Sky Train, Kumasi Airport",
                            labels="[]", social="s", warnings="",
                            sources=json.dumps(["https://citi/x", "https://joy/y", "https://myjoy/z"]))
    pd.update_blog_post(pid, remote_id=remote)
    return pid


SPLIT = json.dumps({"stories": [
    {"headline": "Black Queens beat Mexico in U-17 Women's World Cup opener", "links": ["https://citi/x"]},
    {"headline": "Court halts Accra Sky Train project", "links": ["https://joy/y", "https://not-in-the-list/q"]},
    {"headline": "News roundup: everything else", "links": []}]})                 # a bundle: dropped


def test_a_mixed_draft_is_split_and_removed_everywhere(ctx):
    pid = mixed_draft(ctx)
    llm = ScriptedLLM([SPLIT, DRAFT.format(title="Black Queens beat Mexico in World Cup opener", lead="The Black Queens won."),
                       DRAFT.format(title="Court halts Accra Sky Train project", lead="A court halted the Sky Train.")])
    ctx.router = Router({"chat": [llm]})
    f = blog.BlogFixDrafts(ctx)
    assert f.risky and "split into separate one-story drafts, then remove this one (also from Blogger)" in f.describe_call({})
    text = take_reports(f.run())[1][0]
    assert text.startswith("✅ Done: fixed 1 draft(s); every new draft covers one story.")
    assert "split into: #2 “Black Queens beat Mexico in World Cup opener”; #3 “Court halts Accra Sky Train project”" in text
    pd = personal(ctx.memory)
    assert pd.get_blog_post(pid)["status"] == "replaced" and ("DELETE", "/posts/r9") in ctx.blogger_calls
    assert [p["title"] for p in sorted(pd.blog_posts("draft"), key=lambda p: p["id"])] == [
        "Black Queens beat Mexico in World Cup opener", "Court halts Accra Sky Train project"]
    assert "ONE story only" in llm.calls[1]["messages"][0]["content"]           # written with the one-story rule
    assert "https://not-in-the-list/q" not in llm.calls[2]["messages"][0]["content"]


def test_a_draft_that_cant_be_split_is_kept(ctx):
    pid = mixed_draft(ctx)
    ctx.router = Router({"chat": [ScriptedLLM(['{"stories": []}'])]})
    text = take_reports(blog.BlogFixDrafts(ctx).run())[1][0]
    assert "❌ not fixed" in text and personal(ctx.memory).get_blog_post(pid)["status"] == "draft"
    assert ("DELETE", "/posts/r9") not in ctx.blogger_calls


def test_a_single_story_draft_is_rewritten(ctx):
    pd = personal(ctx.memory)
    pid = pd.add_blog_draft(topic="Black Queens win U-17 World Cup opener", title="Black Queens win, plus other news",
                            html="<p>x</p>", labels="[]", social="s", warnings="", sources=json.dumps(["https://citi/x"]))
    ctx.router = Router({"chat": [ScriptedLLM([DRAFT.format(title="Black Queens open U-17 World Cup with a win",
                                                            lead="The Black Queens won.")])]})
    text = take_reports(blog.BlogFixDrafts(ctx).run(draft_ids=[pid]))[1][0]
    assert "rewritten as: #2 “Black Queens open U-17 World Cup with a win”" in text
    assert pd.get_blog_post(pid)["status"] == "replaced"


def test_nothing_mixed_nothing_to_do(ctx):
    personal(ctx.memory).add_blog_draft(topic="t", title="Black Queens win U-17 World Cup opener", html="x")
    ctx.router = Router({"chat": [ScriptedLLM([])]})
    assert "nothing to fix" in blog.BlogFixDrafts(ctx).run()


def test_a_few_per_run_and_says_how_many_are_left(ctx):
    for i in range(5):
        mixed_draft(ctx, remote=f"r{i}")
    f = blog.BlogFixDrafts(ctx)
    assert "(3 more mixed draft(s) left for next time)" in f.describe_call({"max_drafts": 2})


def test_requests_reach_the_tool(memory, embedder):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    for q in ("edit the drafts to keep each article focused on its own news", "fix my drafts",
              "split the mixed drafts into separate posts"):
        assert "blog_fix_drafts" in [s.name for s in reg.select(q, 6)], q
