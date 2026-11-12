"""'How many drafts do you have in Blogger?' gets the number (from Blogger itself), not the pacing speech."""
import re

import pytest

from conftest import ScriptedLLM
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, blog
from jarvis.skills.base import SkillError


def fake_blogger(monkeypatch, drafts=23, live=41, fail=False):
    def req(ctx, method, path, **kw):
        if fail:
            raise SkillError("Blogger API error 503")
        if path == "":
            return {"posts": {"totalItems": live}}
        page = int((kw.get("params") or {}).get("pageToken") or 0)
        items = [{"id": str(i), "title": f"D{i}"} for i in range(page, min(drafts, page + 50))]
        return {"items": items, **({"nextPageToken": str(page + 50)} if page + 50 < drafts else {})}
    monkeypatch.setattr(blog, "blogger_request", req)


@pytest.fixture
def ctx(memory):
    return SkillContext(config={"blog": {"blogger_blog_id": "9"}}, memory=memory, router=None)


def test_counts_from_blogger_first(ctx, monkeypatch):
    fake_blogger(monkeypatch, drafts=73)
    pd = personal(ctx.memory)
    for i in range(2):
        pd.add_blog_draft(topic="t", title=f"Local {i}", html="x")         # not in Blogger yet
    out = blog.BlogDraftCount(ctx).run()
    assert out.startswith("Right now in Blogger: 73 drafts (not published) and 41 published posts.")
    assert "On this computer: 2 more drafts not in Blogger yet" in out and "5-a-day" not in out


def test_all_in_blogger(ctx, monkeypatch):
    fake_blogger(monkeypatch, drafts=1, live=1)
    out = blog.BlogDraftCount(ctx).run()
    assert out == "Right now in Blogger: 1 draft (not published) and 1 published post. Every draft I've written is already in Blogger."


def test_blogger_unreachable_says_so(ctx, monkeypatch):
    fake_blogger(monkeypatch, fail=True)
    assert blog.BlogDraftCount(ctx).run().startswith("I couldn't check Blogger just now")


@pytest.mark.parametrize("q", ["How many drafts do you have in the blogger site now",
                               "Current how many drafts do you have in the blogger?"])
def test_the_users_questions_get_the_count(ctx, monkeypatch, embedder, q):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    fake_blogger(monkeypatch)
    router = Router({"chat": [ScriptedLLM([])], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    ctx.router = router
    reg = SkillRegistry.discover(ctx, embedder)
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, ctx.memory, lambda d: True, learn=False)
    assert a.run(q).startswith("Right now in Blogger: 23 drafts")


def test_limit_questions_still_get_the_pace(ctx):
    assert re.search(blog.BlogQueueStatus.direct, "what's the daily limit for drafts", re.I)
    assert not re.search(blog.COUNT_DIRECT, "what's the daily limit for drafts", re.I)
