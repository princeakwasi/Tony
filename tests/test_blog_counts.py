"""Blog numbers come from Blogger itself (posts the user published by hand count too), and Tony re-checks instead
of asking the user for them."""
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext
from jarvis.skills import blog
from jarvis.skills.base import SkillError

LIVE = [{"id": "111", "title": "Faith in Hard Times", "published": "2026-11-12T09:00:00+01:00", "url": "https://b/1"},
        {"id": "222", "title": "Tithing Explained", "published": "2026-11-10T18:00:00+01:00", "url": "https://b/2"},
        {"id": "333", "title": "Prayer Basics", "published": "2026-11-08T07:00:00+01:00", "url": "https://b/3"}]


def fake_blogger(calls, pages=None):
    pages = pages or [{"items": [dict(x) for x in LIVE[:2]], "nextPageToken": "T2"}, {"items": [dict(LIVE[2])]}]

    def req(ctx, method, path, **kw):
        calls.append((method, path, dict(kw.get("params") or {}) if isinstance(kw.get("params"), dict) else kw.get("params")))
        if path == "/posts":
            return pages[1] if (kw["params"].get("pageToken") == "T2") else pages[0]
        if path == "":
            return {"posts": {"totalItems": 42}}
        if path == "/pageviews":
            return {"counts": [{"timeRange": "SEVEN_DAYS", "count": "120"}, {"timeRange": "ALL_TIME", "count": "308"}]}
        raise SkillError("unexpected")
    return req


def ctx(memory):
    return SkillContext(config={"blog": {"blogger_blog_id": "9"}}, memory=memory, router=None)


def test_live_posts_follow_every_page(memory, monkeypatch):
    calls = []
    monkeypatch.setattr(blog, "blogger_request", fake_blogger(calls))
    out = blog.blogger_live_posts(ctx(memory))
    assert [p["id"] for p in out] == ["111", "222", "333"]
    assert calls[0][2]["status"] == "live" and calls[1][2]["pageToken"] == "T2"


def test_drafts_published_by_hand_are_marked_published(memory):
    pd = personal(memory)
    pid = pd.add_blog_draft(topic="t", title="Tithing Explained", html="<p>x</p>")
    pd.update_blog_post(pid, remote_id="222")
    assert blog.sync_published(ctx(memory), LIVE) == 1
    p = [x for x in pd.blog_posts("", limit=10) if x["id"] == pid][0]
    assert p["status"] == "published" and p["url"] == "https://b/2"


def test_stats_count_what_is_live_on_blogger(memory, monkeypatch):
    calls = []
    monkeypatch.setattr(blog, "blogger_request", fake_blogger(calls))
    monkeypatch.setattr(blog, "adsense_report", lambda *a: (_ for _ in ()).throw(SkillError("not linked")))
    out = blog.BlogStats(ctx(memory)).run()
    assert "Published on Blogger in the last 7 days: 3" in out and "Faith in Hard Times (2026-11-12)" in out
    assert "Live posts in total: 42" in out and "all time 308" in out
    assert "startDate" in [c for c in calls if c[1] == "/posts"][0][2]           # only the last 7 days are fetched


def test_stats_say_plainly_when_blogger_doesnt_answer(memory, monkeypatch):
    def down(ctx, method, path, **kw):
        raise SkillError("Blogger API error 503")
    monkeypatch.setattr(blog, "blogger_request", down)
    monkeypatch.setattr(blog, "adsense_report", lambda *a: (_ for _ in ()).throw(SkillError("not linked")))
    out = blog.BlogStats(ctx(memory)).run()
    assert "at least 0" in out and "only the ones I published myself" in out


def test_tony_rechecks_instead_of_asking(memory, embedder):
    from conftest import ScriptedLLM, call
    from jarvis.agent import Agent
    from jarvis.agent.loop import asks_user_for_facts
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    assert asks_user_for_facts("How many posts have you published this week?")
    assert not asks_user_for_facts("How many copies do you want?")
    llm = ScriptedLLM([call("ask_user", '{"question": "How many posts have you published this week?"}'),
                       call("blog_stats", "{}", id="c2"), "Blogger shows 3 posts in the last 7 days."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    asked = []
    reg.skills["ask_user"].run = lambda **k: asked.append(k) or "5"
    reg.skills["blog_stats"].run = lambda: "Published on Blogger in the last 7 days: 3"
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    assert a.run("We have published more posts, why are you saying 1") == "Blogger shows 3 posts in the last 7 days."
    assert asked == []
    assert "don't ask the user for facts" in llm.calls[1]["messages"][-1]["content"]
