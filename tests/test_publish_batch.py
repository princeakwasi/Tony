"""'Publish 5 drafts': each is published AND shared on Facebook and X, one after the other, with one approval and
one report at the end ("Ready for your next instruction")."""
import pytest

from jarvis import channels
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, blog
from jarvis.skills.base import SkillError, take_reports


@pytest.fixture
def env(memory, monkeypatch):
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "9", "publish_spacing_seconds": 20}}, memory=memory, router=None)
    pd = personal(memory)
    ids = [pd.add_blog_draft(topic="t", title=f"Story {i}", html="<p>x</p>", labels="[]", social=f"Teaser {i}",
                             warnings="", originality=100.0) for i in range(1, 7)]
    published, shared, sleeps, progress = [], [], [], []

    def fake_blogger(ctx, method, path, **kw):
        n = len(published) + 1
        published.append(kw.get("json", {}).get("title"))
        return {"url": f"https://b/{n}", "status": "LIVE"}
    monkeypatch.setattr(blog, "blogger_request", fake_blogger)
    state = {"results": {}}

    def fake_share(ctx, url, text, nets, shares, again=False, **kw):
        shared.append((url, tuple(nets)))
        out = []
        for n in nets:
            r = state["results"].get((url, n), "posted")
            if r == "posted":
                shares[n] = "posted now"
                out.append(f"{blog.NETWORK_NAMES[n]}: posted on your own account ✅")
            else:
                out.append(f"{blog.NETWORK_NAMES[n]}: {r}")
        return out
    monkeypatch.setattr(blog, "share_from_own_accounts", fake_share)
    monkeypatch.setattr(blog.BlogPublish, "_sleep", staticmethod(lambda s: sleeps.append(s)))
    channels.set_progress(progress.append)
    yield ctx, ids, published, shared, sleeps, progress, state
    channels.set_progress(None)


def test_five_drafts_one_after_the_other(env):
    ctx, ids, published, shared, sleeps, progress, _ = env
    p = blog.BlogPublish(ctx)
    desc = p.describe_call({"count": 5})
    assert desc.startswith("publish these 5 drafts one after the other (about 20 s apart)")
    assert "1. #1 Story 1" in desc and "5. #5 Story 5" in desc and "6." not in desc
    text = take_reports(p.run(count=5))[1][0]
    assert published == [f"Story {i}" for i in range(1, 6)]                              # oldest first, in order
    assert [s[1] for s in shared] == [("facebook", "x")] * 5                              # every one shared on both
    assert sleeps == [20.0] * 4 and len(progress) == 5 and progress[1].startswith("publishing and sharing 2 of 5")
    assert text.startswith("✅ Done: published all 5 drafts and shared each on Facebook and X.")
    assert "1. “Story 1”: Blogger ✅ · Facebook ✅ · X ✅" in text and text.endswith("Ready for your next instruction.")
    assert all(personal(ctx.memory).get_blog_post(i)["status"] == "published" for i in ids[:5])
    assert personal(ctx.memory).get_blog_post(ids[5])["status"] == "draft"               # the 6th is untouched


def test_sign_in_needed_on_x_stops_x_for_the_rest(env):
    ctx, _, _, shared, _, _, state = env
    state["results"][("https://b/1", "x")] = "you aren't signed in to X in my Edge window. I left its page open there"
    text = take_reports(blog.BlogPublish(ctx).run(count=3))[1][0]
    assert [s[1] for s in shared] == [("facebook", "x"), ("facebook",), ("facebook",)]  # X not hit again
    assert text.startswith("⚠️ Published 3 of 3 drafts; some steps didn't work:")
    assert "2. “Story 2”: Blogger ✅ · Facebook ✅ · X ❌" in text and "sign in to X in my Edge window first" in text


def test_one_failing_draft_doesnt_stop_the_others(env):
    ctx, ids, published, _, _, _, _ = env
    personal(ctx.memory).update_blog_post(ids[1], originality=80.0)
    text = take_reports(blog.BlogPublish(ctx).run(draft_ids=ids[:3]))[1][0]
    assert published == ["Story 1", "Story 3"]
    assert "2. “Story 2”: ❌ not published" in text and "only 80.0% original" in text


def test_google_block_stops_the_batch(env, monkeypatch):
    ctx, _, published, _, _, _, _ = env

    def blocked(ctx, method, path, **kw):
        raise SkillError("Blogger API error 403: Verify your info")
    monkeypatch.setattr(blog, "blogger_request", blocked)
    text = take_reports(blog.BlogPublish(ctx).run(count=3))[1][0]
    assert "Google stopped apps from publishing" in text and text.count("not published") == 3


def test_single_publish_also_shares_and_hands_back(env):
    ctx, ids, _, shared, _, _, _ = env
    text = take_reports(blog.BlogPublish(ctx).run(draft_id=ids[0]))[1][0]
    assert shared[0][1] == ("facebook", "x") and text.startswith("✅ Done: “Story 1” is published on Blogger and shared")
    assert text.endswith("Ready for your next instruction.")


def test_already_live_post_is_shared_not_republished(env):
    ctx, ids, published, shared, _, _, _ = env
    personal(ctx.memory).update_blog_post(ids[0], status="published", url="https://b/live")
    text = take_reports(blog.BlogPublish(ctx).run(draft_id=ids[0]))[1][0]
    assert published == [] and shared == [("https://b/live", ("facebook", "x"))] and "was already live" in text


def test_nothing_to_publish(env, memory):
    ctx, ids, *_ = env
    for i in ids:
        personal(memory).update_blog_post(i, status="published", url="u")
    with pytest.raises(SkillError, match="no drafts waiting"):
        blog.BlogPublish(ctx).run(count=5)


def test_agent_publishes_five_with_one_approval(env, embedder):
    from conftest import ScriptedLLM, call
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    ctx, *_ = env
    llm = ScriptedLLM([call("blog_publish", '{"count": 5}'), "All done."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    ctx.router = router
    reg = SkillRegistry.discover(ctx, embedder)
    asked = []
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, ctx.memory, lambda d: asked.append(d) or True,
                          learn=False)
    out = a.run("publish 5 drafts and report back")
    assert len(asked) == 1 and "publish these 5 drafts" in asked[0]
    assert out.startswith("✅ Done: published all 5 drafts") and out.rstrip().endswith("Ready for your next instruction.")
