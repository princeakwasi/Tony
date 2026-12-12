"""'Share it on my personal Facebook and X': posted from the user's own accounts through the share pages (like the
post's share buttons), one approval, never twice, never by publishing again or asking for API keys."""
import json

import pytest

from jarvis.memory.personal import personal
from jarvis.skills import SkillContext
from jarvis.skills import blog


class FakeBrowser:
    def __init__(self, results):
        self.results, self.calls = results, []

    def share(self, net, url, text, title=""):
        self.calls.append((net, url, text))
        return self.results[net]


@pytest.fixture
def setup(memory, monkeypatch):
    import jarvis.integrations.browser as br
    import jarvis.skills.browser_skills as bs
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "9"}}, memory=memory, router=None)
    monkeypatch.setattr(bs.OpenEdgeWindow, "run", lambda self, url="": "open")
    fb = FakeBrowser({"facebook": {"status": "posted"}, "x": {"status": "posted"}})
    monkeypatch.setattr(br, "get_browser", lambda c: fb)
    pd = personal(memory)
    old = pd.add_blog_draft(topic="t", title="Older post", html="x", social="old teaser")
    pd.update_blog_post(old, status="published", url="https://b/old", published="2026-11-01T09:00:00+00:00")
    new = pd.add_blog_draft(topic="t", title="Ghana Trending News Roundup", html="x", social="Catch up on Ghana")
    pd.update_blog_post(new, status="published", url="https://b/new", published="2026-11-12T09:00:00+00:00")
    return ctx, fb, new


def test_shares_the_newest_post_on_both(setup):
    ctx, fb, new = setup
    s = blog.ShareBlogPost(ctx)
    assert s.risky and "“Ghana Trending News Roundup” (https://b/new) on your own Facebook and X" in s.describe_call({})
    out = s.run()
    assert [c[:2] for c in fb.calls] == [("facebook", "https://b/new"), ("x", "https://b/new")]
    assert fb.calls[0][2] == "Catch up on Ghana" and "Facebook: posted" in out and "X: posted" in out
    shares = json.loads(personal(ctx.memory).get_blog_post(new)["shares"])
    assert shares["facebook"].startswith("posted") and shares["x"].startswith("posted")


def test_never_posts_twice_unless_asked(setup):
    ctx, fb, _ = setup
    blog.ShareBlogPost(ctx).run()
    fb.calls.clear()
    out = blog.ShareBlogPost(ctx).run()
    assert fb.calls == [] and out.count("already shared") == 2
    blog.ShareBlogPost(ctx).run(networks="x", again=True)
    assert [c[0] for c in fb.calls] == ["x"]


def test_not_signed_in_and_failures_are_reported_plainly(setup):
    ctx, fb, new = setup
    fb.results = {"facebook": {"status": "login"}, "x": {"status": "failed", "detail": "pressed Post but the site didn't confirm it"}}
    out = blog.ShareBlogPost(ctx).run(draft_id=new)
    assert "aren't signed in to Facebook in my browser window" in out and "X: NOT posted yet (pressed Post" in out and "try again by myself" in out
    assert json.loads(personal(ctx.memory).get_blog_post(new)["shares"] or "{}") == {}


def test_unpublished_draft_is_refused(setup):
    ctx, _, _ = setup
    d = personal(ctx.memory).add_blog_draft(topic="t", title="Draft", html="x")
    with pytest.raises(blog.SkillError, match="isn't published yet"):
        blog.ShareBlogPost(ctx).run(draft_id=d)


def test_x_caption_leaves_room_for_the_link(setup):
    ctx, fb, new = setup
    blog.ShareBlogPost(ctx).run(networks="x", caption="word " * 100)
    assert len(fb.calls[0][2]) + 24 <= 280


def test_share_requests_reach_the_tool(memory, embedder):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    for q in ("Share it on my personal Facebook and personal X account", "share the post", "tweet it"):
        assert "share_blog_post" in [s.name for s in reg.select(q, 6)], q
