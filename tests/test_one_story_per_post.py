"""The user's rule: one story per blog post, no unrelated news. Enforced in code (not just promised), and when the
user corrects how Tony works, the rule is saved and reaches the writer."""
import pytest

from conftest import ScriptedLLM, call
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, blog
from jarvis.skills.base import SkillError


@pytest.mark.parametrize("text", [
    "Ghana Trending News Roundup: U‑17 Women’s World Cup, Media Fund, Sky Train, Kumasi Airport, Keta Port",
    "U-17 Women World Cup, Media Fund, Sky Train, Kumasi Airport", "Top stories this week",
    "Cedi falls; fuel prices rise again; teachers strike", "Ghana news today", "Weekend recap"])
def test_bundles_are_recognised(text):
    assert blog.multi_story(text)


@pytest.mark.parametrize("text", [
    "Black Stars beat Nigeria 2-1 in World Cup qualifier", "Sarkodie, Stonebwoy and Shatta Wale to perform at Afronation",
    "Inflation, fuel prices and transport fares rise in Ghana", "Kumasi Airport opens new terminal: what travellers need to know",
    "Black Queens win U-17 World Cup opener", "Cedi falls; experts blame imports"])
def test_single_stories_pass(text):
    assert not blog.multi_story(text)


def test_sources_about_other_stories_are_dropped():
    assert not blog.about_the_story("Black Queens win U-17 World Cup opener",
                                    "A court has ordered a halt to the Sky Train project in Accra")
    assert blog.about_the_story("Black Queens win U-17 World Cup opener", "The Black Queens beat Mexico in their opener")


@pytest.fixture
def ctx(memory, tmp_path):
    return SkillContext(memory=memory, config={"python": {"workdir": str(tmp_path)}, "blog": {"save_to_blogger": False}},
                        router=None)


def test_drafting_a_bundle_is_refused(ctx):
    from jarvis.llm.router import Router
    ctx.router = Router({"chat": [ScriptedLLM([])]})
    with pytest.raises(SkillError, match="ONE story per post.*blog_draft_batch"):
        blog.BlogDraftPost(ctx).run(topic="Ghana news roundup: World Cup, Sky Train, Kumasi Airport")


DRAFT = """TITLE: {title}
META: m
LABELS: Ghana, Sport
SOCIAL: s
BODY:
<h2>What happened</h2><p>The Black Queens beat Mexico 2 to 0 in their opener, <a href="https://citi/x">according to Citi</a>.</p>
<h2>Why it matters</h2><p>A strong start gives the young side a real chance of reaching the knockout rounds, and the coaching
staff now has a settled shape to build on before the next group match later this week.</p>"""
SOURCE = "the black queens beat mexico in their world cup opener on sunday, coach says the team is ready " * 5


def _draft(ctx, monkeypatch, titles):
    from jarvis.llm.router import Router
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    llm = ScriptedLLM([DRAFT.format(title=t) for t in titles])
    ctx.router = Router({"chat": [llm]})
    out = blog.BlogDraftPost(ctx).run(topic="Black Queens win U-17 World Cup opener")
    return out, llm


def test_writer_is_told_one_story_and_the_users_rules(ctx, monkeypatch):
    ctx.memory.upsert_fact("User wants each blog post to cover one story only, with no unrelated news.", source="manual")
    _, llm = _draft(ctx, monkeypatch, ["Black Queens open U-17 World Cup with win over Mexico"])
    prompt = llm.calls[0]["messages"][0]["content"]
    assert "ONE story only" in prompt and "ignore them completely" in prompt
    assert "The user's own rules for their posts" in prompt and "one story only, with no unrelated news" in prompt


def test_a_bundled_title_is_rewritten_once(ctx, monkeypatch):
    out, llm = _draft(ctx, monkeypatch, ["Ghana News Roundup: World Cup, Sky Train, Kumasi Airport",
                                         "Black Queens open U-17 World Cup with win over Mexico"])
    assert len(llm.calls) == 2 and "mixed several stories" in llm.calls[1]["messages"][0]["content"]
    post = personal(ctx.memory).get_blog_post(1)
    assert post["title"] == "Black Queens open U-17 World Cup with win over Mexico" and not post["warnings"]


def test_still_bundled_is_flagged_and_cannot_be_published(ctx, monkeypatch):
    _draft(ctx, monkeypatch, ["Ghana News Roundup: World Cup, Sky Train, Kumasi Airport"] * 2)
    post = personal(ctx.memory).get_blog_post(1)
    assert blog.MIXED in post["warnings"]
    with pytest.raises(SkillError, match="mixes several unrelated stories"):
        blog.BlogPublish(ctx)._publish_on_blogger(post)


def test_promise_about_the_future_makes_tony_save_the_rule(memory, embedder):
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    llm = ScriptedLLM([
        "You're right, Sir. I'll make sure to keep each article focused on its main topic from now on.",
        call("remember", '{"fact": "User wants each blog post to cover one story only, no unrelated news"}'),
        "Saved: one story per post, no unrelated news."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    out = a.run("Don't put unrelated news in one article")
    assert out == "Saved: one story per post, no unrelated news."
    assert "Call remember NOW" in llm.calls[1]["messages"][-1]["content"]
    assert any("one story" in f["text"] for f in memory.list_facts())


def test_publish_n_skips_mixed_drafts_and_says_so(ctx, monkeypatch):
    from jarvis.skills.base import take_reports
    pd = personal(ctx.memory)
    mixed = pd.add_blog_draft(topic="t", title="Ghana News Roundup: World Cup, Sky Train, Kumasi Airport", html="x",
                              labels="[]", social="s", warnings="")
    ok = [pd.add_blog_draft(topic="t", title=f"Single story {i}", html="x", labels="[]", social="s", warnings="")
          for i in range(2)]
    monkeypatch.setattr(blog, "blogger_request", lambda c, m, path, **kw: {"url": f"https://b/{kw['json']['title'][-1]}"})
    monkeypatch.setattr(blog, "share_from_own_accounts", lambda *a, **k: [])
    monkeypatch.setattr(blog.BlogPublish, "_sleep", staticmethod(lambda s: None))
    text = take_reports(blog.BlogPublish(ctx).run(count=2, share_facebook=False, share_x=False))[1][0]
    assert pd.get_blog_post(mixed)["status"] == "draft" and all(pd.get_blog_post(i)["status"] == "published" for i in ok)
    assert f"Skipped 1 waiting draft(s) that mix several stories (one story per post): #{mixed}" in text


def test_the_rule_reaches_every_draft_even_with_nothing_saved(ctx, monkeypatch):
    _, llm = _draft(ctx, monkeypatch, ["Black Queens open U-17 World Cup with win over Mexico"])
    assert "One story per post: never put unrelated news in the same article" in llm.calls[0]["messages"][0]["content"]


def test_topic_finder_never_offers_roundups(ctx, monkeypatch):
    import datetime as dt
    now = dt.datetime.now().astimezone()
    heads = [{"title": "Newspaper headlines today: Monday", "link": "https://a/1", "source": "A", "when": now, "site": ""},
             {"title": "Black Queens win U-17 World Cup opener", "link": "https://b/1", "source": "B", "when": now, "site": ""}]
    monkeypatch.setattr(blog, "fetch_headlines", lambda u: heads)
    monkeypatch.setattr(blog, "fetch_trends", lambda geo: [])
    ctx.config["blog"]["feeds"] = {"ghana": ["https://feed"], "world": []}
    titles = [t["title"] for t in blog.BlogFindTopics(ctx).topics("ghana", 5, "news")]
    assert titles and not any("headlines" in t.lower() for t in titles)


def test_batch_skips_a_bundled_topic_and_drafts_the_rest(ctx, monkeypatch):
    from jarvis.llm.router import Router
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    ctx.router = Router({"chat": [ScriptedLLM([DRAFT.format(title="Black Queens open U-17 World Cup with win over Mexico")])]})
    out = blog.BlogDraftBatch(ctx).run(topics=["Ghana news roundup: World Cup, Sky Train, Kumasi Airport",
                                               "Black Queens win U-17 World Cup opener"])
    assert "Made 1 separate draft(s)" in out and "ONE story per post" in out
