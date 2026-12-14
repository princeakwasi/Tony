import datetime as dt
import json
import time

import httpx
import pytest

from conftest import ScriptedLLM
from jarvis import blog_daily
from jarvis.integrations import google_auth, social
from jarvis.llm.client import AssistantMessage
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.scheduler import DailyJob
from jarvis.skills import SkillContext, SkillError
from jarvis.skills import blog

GN_RSS = """<rss><channel><title>Top stories - Google News</title>
<item><title>Cedi gains against dollar as BoG intervenes - Citi Newsroom</title><link>https://news.google.com/a</link>
<pubDate>{now}</pubDate><source url="https://citinewsroom.com">Citi Newsroom</source></item>
<item><title>BoG intervention pushes cedi gains against the dollar - MyJoyOnline</title><link>https://news.google.com/b</link>
<pubDate>{now}</pubDate><source url="https://myjoyonline.com">MyJoyOnline</source></item>
<item><title>Black Stars squad named for World Cup qualifier - GhanaWeb</title><link>https://news.google.com/c</link>
<pubDate>{old}</pubDate><source url="https://ghanaweb.com">GhanaWeb</source></item>
</channel></rss>"""
TRENDS = """<rss xmlns:ht="https://trends.google.com/trending/rss"><channel>
<item><title>cedi dollar</title><ht:approx_traffic>20,000+</ht:approx_traffic></item></channel></rss>"""


def rfc(d):
    return d.strftime("%a, %d %b %Y %H:%M:%S +0000")


@pytest.fixture
def ctx(memory, tmp_path):
    return SkillContext(memory=memory, config={"python": {"workdir": str(tmp_path)},
                                               "blog": {"blogger_blog_id": "123", "facebook_page_id": "999",
                                                        "feeds": {"ghana": ["https://gn/gh"], "world": []}},
                                               "google": {"client_secret": str(tmp_path / "cs.json"), "token": str(tmp_path / "tok.json")}})


def test_fetch_headlines_and_trends(monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(blog, "get_text", lambda url, timeout=12: TRENDS if "trends" in url else GN_RSS.format(now=rfc(now), old=rfc(now)))
    hs = blog.fetch_headlines("https://gn/gh")
    assert hs[0]["title"] == "Cedi gains against dollar as BoG intervenes" and hs[0]["source"] == "Citi Newsroom"
    assert blog.fetch_trends("GH") == [{"query": "cedi dollar", "traffic": 20000}]


def test_cluster_ranks_multi_outlet_trending_fresh_story_first():
    now = dt.datetime.now().astimezone()
    hs = [{"title": "Cedi gains against dollar as BoG intervenes", "source": "Citi", "when": now, "link": "a", "region": "ghana"},
          {"title": "BoG intervention pushes cedi gains against the dollar", "source": "Joy", "when": now, "link": "b", "region": "ghana"},
          {"title": "Black Stars squad named for World Cup qualifier", "source": "GhanaWeb", "when": now - dt.timedelta(hours=30), "link": "c", "region": "ghana"}]
    ranked = blog.cluster_topics(hs, [{"query": "cedi dollar", "traffic": 20000}], posted=[])
    assert ranked[0]["count"] == 2 and ranked[0]["trend_traffic"] == 20000 and set(ranked[0]["sources"]) == {"Citi", "Joy"}
    assert "Black Stars" in ranked[1]["title"]
    again = blog.cluster_topics(hs, [], posted=["Cedi gains against dollar as BoG intervenes"])
    assert len(again) == 1 and "Black Stars" in again[0]["title"]


def test_find_topics_skill(ctx, monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(blog, "get_text", lambda url, timeout=12: TRENDS if "trends" in url else GN_RSS.format(now=rfc(now), old=rfc(now)))
    out = blog.BlogFindTopics(ctx).run(region="ghana")
    assert out.startswith("1. [ghana] Cedi gains") and "2 reports" in out and "20,000+ searches" in out


DRAFT = """TITLE: Why the cedi is gaining on the dollar this week
META: The Bank of Ghana stepped in. Here's what it means for prices.
LABELS: Ghana, Economy, Cedi
SOCIAL: The cedi is up against the dollar. What changed, and will prices follow?
BODY:
<h2>What happened</h2><p>The cedi strengthened this week <a href="https://citi/x">according to Citi Newsroom</a>, after the central
bank sold dollars to banks. {extra}</p><script>alert(1)</script><p onclick="x()">Traders say "demand cooled after the
announcement" while importers wait to see if it lasts.</p><h2>Sources</h2><ul><li><a href="https://citi/x">Citi</a></li></ul>"""
SOURCE = ("the bank of ghana said on monday it would sell more dollars to commercial banks to ease pressure on the local "
          "currency and support importers through the festive season " * 3 + " demand cooled after the announcement")


def test_parse_and_sanitize_draft():
    d = blog.parse_draft(DRAFT.format(extra=""))
    assert d["title"].startswith("Why the cedi") and d["labels"] == ["Ghana", "Economy", "Cedi"]
    assert "<script>" not in d["html"] and "onclick" not in d["html"] and 'target="_blank"' in d["html"]
    with pytest.raises(SkillError):
        blog.parse_draft("sorry")


def test_copy_check_ignores_quotes_and_catches_lifted_text():
    clean = blog.parse_draft(DRAFT.format(extra=""))["html"]
    assert blog.copied_passages(clean, [SOURCE]) == []  # the quoted 6 words are allowed
    lifted = blog.parse_draft(DRAFT.format(extra="It said it would sell more dollars to commercial banks to ease pressure on the local currency."))["html"]
    hits = blog.copied_passages(lifted, [SOURCE])
    assert hits and "commercial banks to ease pressure on the local currency" in hits[0]


def test_draft_post_retries_when_copied(ctx, monkeypatch):
    monkeypatch.setattr(blog, "_news_sources", lambda topic, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"},
                                                               {"url": "https://citi/y", "title": "", "source": "Citi"},
                                                               {"url": "https://joy/z", "title": "", "source": "Joy"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    lifted = DRAFT.format(extra="It said it would sell more dollars to commercial banks to ease pressure on the local currency.")
    llm = ScriptedLLM([lifted, DRAFT.format(extra="Analysts expect the effect to fade by January.")])
    ctx.router = Router({"chat": [llm]})
    out = blog.BlogDraftPost(ctx).run(topic="Cedi gains against dollar")
    assert out.startswith("Draft #1 ready") and "Copy-check: passed" in out and "2 sources" in out  # deduped by domain
    fix = llm.calls[1]["messages"][0]["content"]
    assert "reused wording" in fix and "commercial banks to ease pressure on the local currency" in fix
    assert "100.0% original after 1 rewrite(s)" in out
    post = personal(ctx.memory).get_blog_post(1)
    assert post["status"] == "draft" and "fade by January" in post["html"] and json.loads(post["sources"]) == ["https://citi/x", "https://joy/z"]
    assert (ctx.config and (blog.expand(str(ctx.config["python"]["workdir"])) / "blog-drafts" / "draft-1.html").exists())


def test_draft_needs_readable_sources(ctx, monkeypatch):
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [])
    ctx.router = Router({"chat": [ScriptedLLM([])]})
    with pytest.raises(SkillError, match="couldn't read any source"):
        blog.BlogDraftPost(ctx).run(topic="x")


@pytest.fixture
def signed_in(ctx, tmp_path):
    (tmp_path / "cs.json").write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}))
    (tmp_path / "tok.json").write_text(json.dumps({"refresh_token": "r", "access_token": "AT", "expires_at": time.time() + 3600}))


def test_publish_to_blogger_and_share(ctx, signed_in, monkeypatch):
    pid = personal(ctx.memory).add_blog_draft(topic="t", title="Cedi story", html="<p>x</p>", labels='["Ghana"]', social="Teaser", warnings="")
    calls = []

    def fake_request(method, url, headers=None, json=None, **kw):
        calls.append((method, url, headers, json))
        return httpx.Response(200, json={"id": "p1", "url": "https://myblog.blogspot.com/2026/11/cedi.html"}, request=httpx.Request(method, url))

    monkeypatch.setattr(blog.httpx, "request", fake_request)
    monkeypatch.setattr(social, "post_to_facebook_page", lambda m, l, page, v: f"https://www.facebook.com/{page}_1")
    shared = []
    monkeypatch.setattr(blog, "share_from_own_accounts",
                        lambda ctx, url, text, nets, shares, again=False, **kw: shared.append((url, nets)) or ["X: posted on your own account ✅"])
    ctx.config["blog"]["facebook_share"] = "page"      # a Page someone chose explicitly (and fully set up)
    ctx.config["blog"].setdefault("facebook_page_id", "999")
    monkeypatch.setenv("FACEBOOK_PAGE_TOKEN", "page-token")
    p = blog.BlogPublish(ctx)
    desc = p.describe_call({"draft_id": pid})
    assert p.risky and "Blogger, your Facebook Page, your own X (its share page" in desc and "Cedi story" in desc
    assert "draft-1.html" in desc
    out = p.run(draft_id=pid)
    assert "• Blogger: live at https://myblog.blogspot.com" in out and "Facebook Page: https://www.facebook.com/999_1" in out
    assert "X: posted on your own account" in out and shared == [("https://myblog.blogspot.com/2026/11/cedi.html", ["x"])]
    m, url, headers, body = calls[0]
    assert m == "POST" and url.endswith("/blogs/123/posts/") and headers["Authorization"] == "Bearer AT" and body["labels"] == ["Ghana"]
    assert personal(ctx.memory).get_blog_post(pid)["status"] == "published"
    assert "already live" in p.run(draft_id=pid)


def test_google_token_refresh(tmp_path, monkeypatch):
    (tmp_path / "cs.json").write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}))
    (tmp_path / "tok.json").write_text(json.dumps({"refresh_token": "r", "access_token": "old", "expires_at": 0}))
    sent = {}

    def fake_post(url, data=None, timeout=None):
        sent.update(data)
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600}, request=httpx.Request("POST", url))

    monkeypatch.setattr(google_auth.httpx, "post", fake_post)
    a = google_auth.GoogleAuth(str(tmp_path / "cs.json"), str(tmp_path / "tok.json"))
    assert a.access_token() == "new" and sent["grant_type"] == "refresh_token" and sent["client_id"] == "cid"
    assert a.access_token() == "new" and json.loads((tmp_path / "tok.json").read_text())["refresh_token"] == "r"
    with pytest.raises(google_auth.GoogleAuthError, match="connect my Google account"):
        google_auth.GoogleAuth(str(tmp_path / "cs.json"), str(tmp_path / "none.json")).access_token()


def test_oauth1_matches_twitter_reference_vector():
    params = {"status": "Hello Ladies + Gentlemen, a signed OAuth request!", "include_entities": "true",
              "oauth_consumer_key": "xvz1evFS4wEEPTGEFPHBog", "oauth_nonce": "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg",
              "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": "1318622958",
              "oauth_token": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb", "oauth_version": "1.0"}
    assert social.oauth1_signature("POST", "https://api.twitter.com/1.1/statuses/update.json", params,
                                   "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
                                   "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE") == "hCtSmYh+iHYCEqBWrE7C7hYmtUk="


def test_post_to_x_and_fit(monkeypatch):
    for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
        monkeypatch.setenv(k, "v")
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None, **kw):
        seen.update(url=url, json=json, auth=headers["Authorization"])
        return httpx.Response(201, json={"data": {"id": "42"}}, request=httpx.Request("POST", url))

    monkeypatch.setattr(social.httpx, "post", fake_post)
    assert social.post_to_x("x" * 400, "https://b.co/p") == "https://x.com/i/web/status/42"
    tweet = seen["json"]["text"]
    assert tweet.endswith(" https://b.co/p") and len(tweet) - len("https://b.co/p") + social.URL_LEN <= 280
    assert seen["auth"].startswith("OAuth ") and 'oauth_signature="' in seen["auth"]
    monkeypatch.delenv("X_API_KEY")
    with pytest.raises(social.SocialError, match="X not set up"):
        social.post_to_x("hi")


def test_post_to_facebook(monkeypatch):
    monkeypatch.setenv("FACEBOOK_PAGE_TOKEN", "tok")
    seen = {}

    def fake_post(url, data=None, timeout=None, **kw):
        seen.update(url=url, data=data)
        return httpx.Response(200, json={"id": "999_7"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(social.httpx, "post", fake_post)
    assert social.post_to_facebook_page("hi", "https://b/p", "999") == "https://www.facebook.com/999_7"
    assert seen["url"] == "https://graph.facebook.com/v27.0/999/feed" and seen["data"]["link"] == "https://b/p"


ADSENSE = {"headers": [{"name": "DATE", "type": "DIMENSION"}, {"name": "ESTIMATED_EARNINGS", "type": "METRIC_CURRENCY", "currencyCode": "USD"},
                       {"name": "PAGE_VIEWS"}, {"name": "CLICKS"}, {"name": "PAGE_VIEWS_RPM", "currencyCode": "USD"}],
           "rows": [{"cells": [{"value": "2026-11-04"}, {"value": "0.84"}, {"value": "410"}, {"value": "3"}, {"value": "2.05"}]}],
           "totals": {"cells": [{}, {"value": "0.84"}, {"value": "410"}, {"value": "3"}, {"value": "2.05"}]}}


def test_blog_stats_with_adsense(ctx, signed_in, monkeypatch):
    def fake_request(method, url, headers=None, params=None, **kw):
        return httpx.Response(200, json={"counts": [{"timeRange": "SEVEN_DAYS", "count": "1520"}, {"timeRange": "ALL_TIME", "count": "40210"}]},
                              request=httpx.Request(method, url))

    def fake_get(url, params=None, headers=None, timeout=None):
        body = {"accounts": [{"name": "accounts/pub-1"}]} if url.endswith("/accounts") else ADSENSE
        assert headers["Authorization"] == "Bearer AT"
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(blog.httpx, "request", fake_request)
    monkeypatch.setattr(blog.httpx, "get", fake_get)
    out = blog.BlogStats(ctx).run()
    assert "7 days 1,520" in out and "all time 40,210" in out
    assert "AdSense: 0.84 USD estimated, 410 page views, 3 clicks, RPM 2.05 USD" in out


def test_daily_job_due_and_persisted(tmp_path):
    j = DailyJob("07:30", lambda: None, tmp_path / "last")
    assert not j.due(dt.datetime(2026, 11, 5, 7, 0)) and j.due(dt.datetime(2026, 11, 5, 8, 0))
    j.mark(dt.datetime(2026, 11, 5, 8, 0))
    assert not j.due(dt.datetime(2026, 11, 5, 23, 0)) and j.due(dt.datetime(2026, 11, 6, 7, 31))


def test_run_daily_drafts_and_notifies(ctx, monkeypatch):
    monkeypatch.setattr(blog.BlogFindTopics, "topics", lambda self, region, count: [{"title": "Unreadable"}, {"title": "Cedi story"}])

    def fake_run(self, topic, source_urls=None):
        if topic == "Unreadable":
            raise SkillError("couldn't read any source articles")
        return 'Draft #7 ready: "Cedi story"\nmore'

    monkeypatch.setattr(blog.BlogDraftPost, "run", fake_run)
    notes = []
    out = blog_daily.run_daily(ctx, notify=lambda t, m: notes.append((t, m)))
    assert out == ['Draft #7 ready: "Cedi story"'] and "review draft 7" in notes[0][1]


# ---------- stricter copy-check, originality, dashes ----------
@pytest.mark.parametrize("raw,want", [
    ("The cedi rose — and traders cheered.", "The cedi rose, and traders cheered."),
    ("Prices rose 10–15 percent", "Prices rose 10 to 15 percent"),
    ("Accra - the capital - was quiet", "Accra, the capital, was quiet"),
    ("It ended -- finally.", "It ended, finally."),
    ("A 24-hour strike by COVID-19 era well-known unions", "A 24-hour strike by COVID-19 era well-known unions"),
    ("He said (— quietly) yes —.", "He said (quietly) yes."),
    ("2019—2020 budget", "2019 to 2020 budget"),
])
def test_remove_dashes(raw, want):
    assert blog.remove_dashes(raw) == want


def test_remove_dashes_html_keeps_links_and_spacing():
    html = '<p>The cedi rose — <a href="https://a-b.com/x-y">according to Citi</a> — this week.</p>'
    out = blog.remove_dashes_html(html)
    assert out == '<p>The cedi rose, <a href="https://a-b.com/x-y">according to Citi</a>, this week.</p>'


def test_parse_draft_strips_dashes_everywhere():
    raw = DRAFT.format(extra="Markets moved — fast.").replace("TITLE: Why", "TITLE: Cedi — why").replace(
        "SOCIAL: The cedi", "SOCIAL: Big news — the cedi")
    d = blog.parse_draft(raw)
    for field in (d["title"], d["social"], d["html"]):
        assert "—" not in field and " - " not in field
    assert "Markets moved, fast." in d["html"]


def test_seven_word_run_is_caught_and_scored():
    post = "<p>Officials confirmed the bank would sell more dollars to commercial banks soon, analysts said.</p>"
    hits, score = blog.copy_check(post, [SOURCE])
    assert hits == ["would sell more dollars to commercial banks"] and 0 < score < 60
    six = "<p>Officials hinted it would sell more dollars eventually.</p>"  # 6-word overlap: allowed
    assert blog.copy_check(six, [SOURCE]) == ([], 100.0)


def test_copy_check_ignores_sources_section():
    post = '<p>Fresh analysis here.</p><h2>Sources</h2><ul><li>the bank of ghana said on monday it would sell</li></ul>'
    assert blog.copy_check(post, [SOURCE]) == ([], 100.0)


def test_two_rewrites_keep_best_and_warn(ctx, monkeypatch):
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    bad = DRAFT.format(extra="It said it would sell more dollars to commercial banks to ease pressure on the local currency.")
    less_bad = DRAFT.format(extra="Reports say it would sell more dollars to commercial banks soon.")
    llm = ScriptedLLM([bad, less_bad, bad])  # 2nd rewrite is worse -> keep the 1st rewrite
    ctx.router = Router({"chat": [llm]})
    out = blog.BlogDraftPost(ctx).run(topic="Cedi")
    assert len(llm.calls) == 3 and "WARNING" in out and "still match a source" in out
    post = personal(ctx.memory).get_blog_post(1)
    assert "Reports say" in post["html"] and post["originality"] == 80.0  # best of the attempts (67.4 vs 80)


def test_publish_refuses_low_originality(ctx, signed_in, monkeypatch):
    pd = personal(ctx.memory)
    pid = pd.add_blog_draft(topic="t", title="T", html="<p>x</p>", labels="[]", social="s", warnings="", originality=91.5)
    p = blog.BlogPublish(ctx)
    assert "Originality: 91.5%" in p.describe_call({"draft_id": pid})
    monkeypatch.setattr(blog.httpx, "request", lambda *a, **k: pytest.fail("must not call Blogger"))
    with pytest.raises(SkillError, match="only 91.5% original"):
        p.run(draft_id=pid)

    def offline(*a, **k):
        raise blog.httpx.ConnectError("offline")
    monkeypatch.setattr(blog.httpx, "request", offline)          # the listing still works with Blogger unreachable
    assert "(91.5% original)" in blog.BlogPosts(ctx).run()


def test_old_database_gets_originality_column(tmp_path, embedder):
    import sqlite3
    from jarvis.memory import MemoryStore
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE blog_posts (id INTEGER PRIMARY KEY, topic TEXT NOT NULL, title TEXT NOT NULL, html TEXT NOT NULL, "
                "labels TEXT DEFAULT '[]', summary TEXT DEFAULT '', social TEXT DEFAULT '', sources TEXT DEFAULT '[]', "
                "warnings TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'draft', url TEXT DEFAULT '', shares TEXT DEFAULT '', "
                "created TEXT NOT NULL, published TEXT)")
    con.commit(); con.close()
    pd = personal(MemoryStore(db, embedder))
    pid = pd.add_blog_draft(topic="t", title="T", html="h", originality=99.0)
    assert pd.get_blog_post(pid)["originality"] == 99.0


def test_entertainment_focus_uses_entertainment_feeds(ctx, monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    seen = []

    def fake_get(url, timeout=12):
        seen.append(url)
        return TRENDS if "trends" in url else GN_RSS.format(now=rfc(now), old=rfc(now))
    monkeypatch.setattr(blog, "get_text", fake_get)
    ctx.config.setdefault("blog", {})["focus"] = "entertainment"
    blog.BlogFindTopics(ctx).run(region="both")
    feeds = [u for u in seen if "trends" not in u]
    assert set(feeds) == set(blog.FOCUS_FEEDS["entertainment"]["ghana"] + blog.FOCUS_FEEDS["entertainment"]["world"])
    seen.clear()
    blog.BlogFindTopics(ctx).run(region="ghana", focus="news")  # explicit focus overrides the setting
    ent = set(blog.FOCUS_FEEDS["entertainment"]["ghana"])
    assert "https://gn/gh" in seen and not ent & set(seen)  # back to the (configured) news feeds


def test_draft_prompt_follows_focus(ctx):
    ent = blog.DRAFT_PROMPT.format(topic="t", sources="s", user_rules="", **blog.FOCUS_STYLE["entertainment"])
    news = blog.DRAFT_PROMPT.format(topic="t", sources="s", user_rules="", **blog.FOCUS_STYLE["news"])
    assert "entertainment blog" in ent and "rumours" in ent and "Entertainment" in ent
    assert "news-and-analysis" in news and "prices, jobs" in news
    assert blog.blog_focus(ctx) == "news"  # default
    ctx.config.setdefault("blog", {})["focus"] = "gossip"  # unknown values fall back safely
    assert blog.blog_focus(ctx) == "news"


def _fake_blogger(monkeypatch, status="DRAFT"):
    calls = []

    def fake_request(method, url, headers=None, json=None, params=None, **kw):
        calls.append((method, url.split("/blogs/123")[1], params, json))
        if url.endswith("/publish") or status == "LIVE":
            body = {"id": "r1", "status": "LIVE", "url": "https://myblog.blogspot.com/2026/11/edited.html"}
        else:
            body = {"id": "r1", "status": "DRAFT", "url": ""}
        return httpx.Response(200, json=body, request=httpx.Request(method, url))
    monkeypatch.setattr(blog.httpx, "request", fake_request)
    monkeypatch.setattr(social, "post_to_facebook_page", lambda m, l, page, v: (_ for _ in ()).throw(social.SocialError("no")))
    monkeypatch.setattr(social, "post_to_x", lambda t, l: (_ for _ in ()).throw(social.SocialError("no")))
    return calls


def test_draft_is_saved_privately_in_blogger(ctx, signed_in, monkeypatch):
    calls = _fake_blogger(monkeypatch)
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    ctx.router = Router({"chat": [ScriptedLLM([DRAFT.format(extra="Analysts expect the effect to fade by January.")])]})
    out = blog.BlogDraftPost(ctx).run(topic="Cedi")
    assert calls == [("POST", "/posts/", {"isDraft": "true"}, calls[0][3])] and calls[0][3]["title"]
    assert "Saved as a private draft in Blogger: https://www.blogger.com/blog/post/edit/123/r1" in out
    assert personal(ctx.memory).get_blog_post(1)["remote_id"] == "r1"
    assert "edit: https://www.blogger.com/blog/post/edit/123/r1" in blog.BlogPosts(ctx).run()


def test_publish_uses_the_edited_blogger_draft(ctx, signed_in, monkeypatch):
    pid = personal(ctx.memory).add_blog_draft(topic="t", title="Old title", html="<p>x</p>", social="Teaser", warnings="")
    personal(ctx.memory).update_blog_post(pid, remote_id="r1")
    calls = _fake_blogger(monkeypatch)
    p = blog.BlogPublish(ctx)
    assert "with your edits" in p.describe_call({"draft_id": pid})
    out = p.run(draft_id=pid)
    assert [(m, path) for m, path, _, _ in calls] == [("GET", "/posts/r1"), ("POST", "/posts/r1/publish")]  # no duplicate post
    assert "• Blogger: live at https://myblog.blogspot.com/2026/11/edited.html" in out
    assert personal(ctx.memory).get_blog_post(pid)["status"] == "published"


def test_publish_when_user_already_published_in_blogger(ctx, signed_in, monkeypatch):
    pid = personal(ctx.memory).add_blog_draft(topic="t", title="T", html="<p>x</p>", social="Teaser", warnings="",
                                              originality=50.0)  # below the gate, but the user published it themselves
    personal(ctx.memory).update_blog_post(pid, remote_id="r1")
    calls = _fake_blogger(monkeypatch, status="LIVE")
    out = blog.BlogPublish(ctx).run(draft_id=pid)
    assert [m for m, *_ in calls] == ["GET"] and "• Blogger: was already live: https://myblog" in out


def test_low_originality_points_to_blogger_editor(ctx, signed_in, monkeypatch):
    pid = personal(ctx.memory).add_blog_draft(topic="t", title="T", html="<p>x</p>", social="", warnings="", originality=50.0)
    personal(ctx.memory).update_blog_post(pid, remote_id="r1")
    _fake_blogger(monkeypatch)
    with pytest.raises(SkillError, match="(?s)only 50.0% original.*tried to redraft it myself.*edited and published in "
                                         "Blogger: https://www.blogger.com/blog/post/edit/123/r1"):
        blog.BlogPublish(ctx).run(draft_id=pid)


def _fake_drafter(monkeypatch, fail=()):
    made = []

    def fake_run(self, topic, source_urls=None, focus=""):
        if topic in fail:
            raise SkillError("couldn't read any source articles")
        made.append(topic)
        n = len(made)
        return (f'Draft #{n} ready: "{topic}" (700 words)\nTeaser: t\nPreview: p\n'
                f"Saved as a private draft in Blogger: https://www.blogger.com/blog/post/edit/123/r{n}\nCopy-check: passed")
    monkeypatch.setattr(blog.BlogDraftPost, "run", fake_run)
    return made


def test_batch_drafts_each_story_separately(ctx, monkeypatch):
    made = _fake_drafter(monkeypatch, fail={"Unreadable"})
    out = blog.BlogDraftBatch(ctx).run(topics=["Sarkodie new album", "Unreadable", "Black Sherif tour"])
    assert made == ["Sarkodie new album", "Black Sherif tour"]  # one draft per story, never merged
    assert "Made 2 separate draft(s)" in out and "edit/123/r1" in out and "edit/123/r2" in out
    assert "Skipped" in out and "Unreadable" in out


def test_batch_by_count_uses_trending_with_spares(ctx, monkeypatch):
    made = _fake_drafter(monkeypatch, fail={"A"})
    monkeypatch.setattr(blog.BlogFindTopics, "topics",
                        lambda self, region, count, focus="": [{"title": t} for t in ["A", "B", "C", "D", "E"]][:count])
    out = blog.BlogDraftBatch(ctx).run(count=2)
    assert made == ["B", "C"] and "Made 2 separate draft(s)" in out


def test_account_verification_refusal_is_explained(ctx, signed_in, monkeypatch):
    body = {"error": {"code": 403, "message": "The caller does not have permission", "status": "PERMISSION_DENIED",
                      "details": [{"@type": "type.googleapis.com/google.rpc.Help",
                                   "links": [{"description": "Verify your info to continue", "url": "https://accounts.google.com/x"}]}]}}
    monkeypatch.setattr(blog.httpx, "request",
                        lambda method, url, **kw: httpx.Response(403, json=body, request=httpx.Request(method, url)))
    with pytest.raises(SkillError, match="verify your account.*blogger.com.*New Post"):
        blog.save_blogger_draft(ctx, "t", "<p>x</p>", [])


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, pw):
        self.user = user

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def _blocked_api(monkeypatch, drafts=(), publish_blocked=True):
    calls = []
    verify = {"error": {"code": 403, "message": "The caller does not have permission", "status": "PERMISSION_DENIED"}}

    def fake_request(method, url, params=None, **kw):
        path = url.split("/blogs/123")[1]
        calls.append((method, path))
        if method == "POST" and (path == "/posts/" or (publish_blocked and path.endswith("/publish"))):
            return httpx.Response(403, json=verify, request=httpx.Request(method, url))
        if method == "GET" and path == "/posts":
            return httpx.Response(200, json={"items": list(drafts)}, request=httpx.Request(method, url))
        if method == "GET":
            return httpx.Response(200, json={"id": "e1", "status": "DRAFT"}, request=httpx.Request(method, url))
        return httpx.Response(200, json={"id": "e1", "status": "LIVE", "url": "https://b/p.html"}, request=httpx.Request(method, url))
    monkeypatch.setattr(blog.httpx, "request", fake_request)
    FakeSMTP.sent = []
    monkeypatch.setattr(blog.smtplib, "SMTP_SSL", FakeSMTP)
    return calls


def _email_setup(ctx, monkeypatch):
    ctx.config.setdefault("blog", {})["post_by_email"] = "storyhub.secret123@blogger.com"
    ctx.config["email"] = {"address": "me@gmail.com"}
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "app-pass")


def test_refused_api_falls_back_to_post_by_email(ctx, signed_in, monkeypatch):
    _email_setup(ctx, monkeypatch)
    _blocked_api(monkeypatch, drafts=[{"id": "e1", "title": "Big  News"}])
    saved = blog.save_blogger_draft(ctx, "Big News", "<p>Hello <b>fans</b></p>", ["Music"])
    assert saved == {"id": "e1", "via": "email"}
    msg = FakeSMTP.sent[0]
    assert msg["To"] == "storyhub.secret123@blogger.com" and msg["Subject"] == "Big News"
    assert "<b>fans</b>" in msg.get_body(("html",)).get_content()


def test_email_fallback_needs_setup_and_is_explained(ctx, signed_in, monkeypatch):
    _blocked_api(monkeypatch)
    with pytest.raises(SkillError, match="403"):  # no post_by_email: the API error is reported as is
        blog.save_blogger_draft(ctx, "T", "<p>x</p>", [])
    ctx.config["blog"]["post_by_email"] = "storyhub.secret123@blogger.com"
    ctx.config["email"] = {}
    with pytest.raises(SkillError, match="email sending isn't set up"):
        blog.save_blogger_draft(ctx, "T", "<p>x</p>", [])


def test_draft_sent_by_email_not_yet_visible(ctx, signed_in, monkeypatch):
    _email_setup(ctx, monkeypatch)
    _blocked_api(monkeypatch, drafts=[])
    monkeypatch.setattr(blog, "find_blogger_draft", lambda c, t, wait=40.0: "")
    assert blog.save_blogger_draft(ctx, "T", "<p>x</p>", []) == {"id": "", "via": "email"}


def test_blocked_publish_tells_user_to_click_publish(ctx, signed_in, monkeypatch):
    _email_setup(ctx, monkeypatch)
    pid = personal(ctx.memory).add_blog_draft(topic="t", title="Big News", html="<p>x</p>", social="", warnings="")
    _blocked_api(monkeypatch, drafts=[{"id": "e1", "title": "Big News"}])  # emailed draft found by title
    with pytest.raises(SkillError, match=r"open https://www.blogger.com/blog/post/edit/123/e1 and click Publish"):
        blog.BlogPublish(ctx).run(draft_id=pid)
    assert personal(ctx.memory).get_blog_post(pid)["remote_id"] == "e1"


def test_clean_topic_normalises_odd_spaces():
    assert blog.clean_topic("Ambassador Xie　Feng’s  remarks at the USCBC　2026 ") == "Ambassador Xie Feng’s remarks at the USCBC 2026"


def test_draft_uses_links_remembered_from_topic_search(ctx, monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(blog, "get_text", lambda url, timeout=12: TRENDS if "trends" in url else GN_RSS.format(now=rfc(now), old=rfc(now)))
    blog.BlogFindTopics(ctx).run(region="ghana")
    title = blog.BlogFindTopics(ctx).topics("ghana", 1)[0]["title"]
    assert blog.recall_topic_domains(ctx, title) == ["citinewsroom.com", "myjoyonline.com"]  # publishers remembered

    asked = {}

    def search(t, n, domains=()):
        asked["domains"] = list(domains)
        return [{"url": "https://citinewsroom.com/2026/cedi-gains", "title": "", "source": "Citi"}]
    monkeypatch.setattr(blog, "_news_sources", search)
    read = []
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: read.append(url) or SOURCE)
    ctx.router = Router({"chat": [ScriptedLLM([DRAFT.format(extra="Analysts expect the effect to fade by January.")])]})
    out = blog.BlogDraftPost(ctx).run(topic=title.replace(" ", "\u3000", 1))  # odd spacing still matches
    assert out.startswith("Draft #") and asked["domains"] == ["citinewsroom.com", "myjoyonline.com"]
    assert read == ["https://citinewsroom.com/2026/cedi-gains"]  # Google News redirect links were never opened


def test_site_search_runs_before_general_search(monkeypatch):
    import sys
    import types
    queries = []

    class FakeDDGS:
        def text(self, q, max_results=6):
            queries.append(q)
            return [{"title": "x", "href": f"https://{q.split('site:')[1]}/story"}] if "site:" in q else []

        def news(self, q, max_results=6):
            queries.append("news:" + q)
            return []
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=FakeDDGS))
    out = blog._news_sources("Sarkodie drops new album", 6, ["pulse.com.gh", "ghanaweb.com"])
    assert queries[:2] == ["Sarkodie drops new album site:pulse.com.gh", "Sarkodie drops new album site:ghanaweb.com"]
    assert [r["url"] for r in out] == ["https://pulse.com.gh/story", "https://ghanaweb.com/story"]


def test_headlines_keep_the_publishers_site(monkeypatch):
    now = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(blog, "get_text", lambda url, timeout=12: GN_RSS.format(now=rfc(now), old=rfc(now)))
    hs = blog.fetch_headlines("https://gn/gh")
    assert [h["domain"] for h in hs] == ["citinewsroom.com", "myjoyonline.com", "ghanaweb.com"]
    assert blog.is_redirect_link(hs[0]["link"]) is True  # Google News links: skipped when reading sources
    assert blog.is_redirect_link("https://citinewsroom.com/2026/x") is False

def test_unreadable_sources_error_says_why(ctx, monkeypatch):
    class Boom:
        def news(self, q, max_results=6):
            raise RuntimeError("202 Ratelimit")

        def text(self, q, max_results=6):
            raise RuntimeError("202 Ratelimit")
    import types
    monkeypatch.setitem(__import__("sys").modules, "ddgs", types.SimpleNamespace(DDGS=Boom))
    ctx.router = Router({"chat": [ScriptedLLM([])]})
    with pytest.raises(SkillError, match="searching found no articles: news search: RuntimeError: 202 Ratelimit"):
        blog.BlogDraftPost(ctx).run(topic="Veterinary officer appeals for support to curb rabies in Bongo")


def test_drafting_uses_writer_role_when_configured(ctx, monkeypatch):
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    chat = ScriptedLLM([], label="groq/chat")
    writer = ScriptedLLM([DRAFT.format(extra="Analysts expect the effect to fade by January.")], label="gemini/writer")
    ctx.router = Router({"chat": [chat], "writer": [writer]})
    assert blog.BlogDraftPost(ctx).run(topic="Cedi").startswith("Draft #")
    assert writer.calls and not chat.calls  # Groq's daily tokens are left for conversation


def test_blogger_saves_are_paced_and_capped(ctx):
    ctx.config.setdefault("blog", {}).update(blogger_saves_per_day=2, blogger_save_spacing_seconds=120, daily_drafts=False)
    t = [1_000_000.0]
    slept = []
    now = lambda: t[0]
    blog.pace_blogger_saves(ctx, now=now, sleep=slept.append)  # first save: no wait
    blog.record_blogger_save(ctx, now=now)
    t[0] += 30
    blog.pace_blogger_saves(ctx, now=now, sleep=slept.append)  # 30s after the last one: waits the other 90s
    assert slept == [90.0]
    blog.record_blogger_save(ctx, now=now)
    with pytest.raises(SkillError, match="daily safety limit is reached \\(2 drafts per 24 hours"):
        blog.pace_blogger_saves(ctx, now=now, sleep=slept.append)
    t[0] += 86400  # a day later the limit has reset
    blog.pace_blogger_saves(ctx, now=now, sleep=slept.append)


def test_sync_sends_local_drafts_to_blogger(ctx, signed_in, monkeypatch):
    pd = personal(ctx.memory)
    a = pd.add_blog_draft(topic="a", title="Older", html="<p>a</p>", social="", warnings="")
    b = pd.add_blog_draft(topic="b", title="Newer", html="<p>b</p>", social="", warnings="")
    pd.update_blog_post(b, remote_id="already")  # already in Blogger: skipped
    c = pd.add_blog_draft(topic="c", title="Newest", html="<p>c</p>", social="", warnings="")
    ctx.config.setdefault("blog", {}).update(blogger_saves_per_day=10, blogger_save_spacing_seconds=0)
    sent = []
    monkeypatch.setattr(blog, "_api_save_draft", lambda ctx, title, html, labels: sent.append(title) or f"id-{title}")
    out = blog.BlogSyncDrafts(ctx).run()
    assert sent == ["Newest", "Older"] and "Sent 2 draft(s)" in out  # newest first: news goes stale
    assert pd.get_blog_post(a)["remote_id"] == "id-Older" and pd.get_blog_post(c)["remote_id"] == "id-Newest"
    assert "already in Blogger" in blog.BlogSyncDrafts(ctx).run()


def test_each_draft_is_also_saved_as_a_text_file_on_the_desktop(ctx, monkeypatch, tmp_path):
    monkeypatch.setattr(blog, "_news_sources", lambda t, n, *a: [{"url": "https://citi/x", "title": "", "source": "Citi"}])
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    ctx.router = Router({"chat": [ScriptedLLM([DRAFT.format(extra="Analysts expect the effect to fade by January.")])]})
    out = blog.BlogDraftPost(ctx).run(topic="Cedi")
    files = list((tmp_path / "Desktop" / "Blogger").glob("*.txt"))
    assert len(files) == 1 and files[0].name.startswith("001 - Why the cedi is gaining")
    assert f"Text file for review: {files[0]}" in out
    text = files[0].read_text(encoding="utf-8-sig")
    assert "TITLE: Why the cedi is gaining on the dollar this week" in text and "TEASER (for Facebook/X):" in text
    assert "WHAT HAPPENED" in text and "according to Citi Newsroom (https://citi/x)" in text  # readable, links kept
    assert "<h2>What happened</h2>" in text  # HTML section for Blogger's HTML view
    raw = files[0].read_bytes()
    assert b"\r\n" in raw and b"\r\r\n" not in raw  # Notepad line endings, not doubled


def test_export_existing_drafts(ctx, tmp_path):
    pd = personal(ctx.memory)
    pd.add_blog_draft(topic="a", title='Sarkodie: "New album"?', html="<p>One</p>", social="", warnings="")
    pd.add_blog_draft(topic="b", title="Second", html="<p>Two</p>", social="", warnings="")
    out = blog.BlogExportDrafts(ctx).run()
    names = sorted(p.name for p in (tmp_path / "Desktop" / "Blogger").glob("*.txt"))
    assert names == ["001 - Sarkodie New album.txt", "002 - Second.txt"]  # unsafe filename characters removed
    assert "Saved 2 draft(s)" in out


def test_sync_never_blocks_and_tells_the_real_schedule(ctx, signed_in, monkeypatch):
    pd = personal(ctx.memory)
    for i in range(4):
        pd.add_blog_draft(topic=str(i), title=f"Story {i}", html="<p>x</p>", social="", warnings="")
    ctx.config.setdefault("blog", {}).update(blogger_saves_per_day=3, blogger_save_spacing_seconds=1200)
    sent = []
    monkeypatch.setattr(blog, "_api_save_draft", lambda ctx, title, html, labels: sent.append(title) or f"id-{title}")
    monkeypatch.setattr(blog.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("must not wait")))
    out = blog.BlogSyncDrafts(ctx).run()
    assert sent == ["Story 3"] and "Sent 1 draft(s)" in out            # one now; the spacing holds the rest
    assert "3 draft(s) are waiting" in out and "automatically" in out and "in about 20 minutes" in out
    assert blog.sync_next_draft(ctx) is None                           # not time yet: nothing sent, nothing raised


def test_drafts_drip_into_blogger_by_themselves(ctx, signed_in, monkeypatch):
    from jarvis.runtime import Runtime
    pd = personal(ctx.memory)
    for i in range(3):
        pd.add_blog_draft(topic=str(i), title=f"Story {i}", html="<p>x</p>", social="", warnings="")
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(blog.time, "time", lambda: clock["t"])
    ctx.config.setdefault("blog", {}).update(blogger_blog_id="1", blogger_saves_per_day=2, blogger_save_spacing_seconds=1200, daily_drafts=False)
    sent = []
    monkeypatch.setattr(blog, "_api_save_draft", lambda ctx, title, html, labels: sent.append(title) or f"id-{title}")

    class App:
        cfg, memory, router = ctx.config, ctx.memory, None
    said = []
    rt = Runtime(App(), [])
    rt.say = lambda text, **k: said.append(text)
    rt._start_blog_drip(interval=3600)
    rt._blog_drip_tick()
    assert sent == ["Story 2"]
    rt._blog_drip_tick()                                               # a minute later: too soon
    assert sent == ["Story 2"]
    clock["t"] += 1300
    rt._blog_drip_tick()
    assert sent == ["Story 2", "Story 1"]
    clock["t"] += 1300
    rt._blog_drip_tick()                                               # daily cap of 2 reached
    assert len(sent) == 2
    clock["t"] += 86400
    rt._blog_drip_tick()
    assert sent == ["Story 2", "Story 1", "Story 0"] and any("All your blog drafts are now in Blogger" in s for s in said)
    rt.stop()


def test_draft_limit_questions_get_the_truth_not_the_model(ctx, signed_in):
    import re
    ctx.config.setdefault("blog", {}).update(blogger_saves_per_day=12, blogger_save_spacing_seconds=1200, daily_drafts=False)
    out = blog.BlogQueueStatus(ctx).run()
    assert "no 5-a-day rule" in out and "12 drafts per 24 hours" in out and "MY OWN safety setting" in out
    for q in ("why can you only send 5 drafts a day to blogger?", "what's the blogger limit"):
        assert re.search(blog.BlogQueueStatus.direct, q, re.I), q
    assert re.search(blog.COUNT_DIRECT, "how many drafts are waiting", re.I)        # a count question: the numbers
    assert not re.search(blog.BlogQueueStatus.direct, "write a blog draft about the Black Stars", re.I)


def test_publishing_shares_to_your_own_profile_by_default(ctx, signed_in, monkeypatch):
    import webbrowser
    pid = personal(ctx.memory).add_blog_draft(topic="t", title="Cedi story", html="<p>x</p>", labels="[]", social="Teaser", warnings="")
    monkeypatch.setattr(blog.httpx, "request", lambda method, url, **kw: httpx.Response(
        200, json={"id": "p1", "url": "https://myblog.blogspot.com/cedi.html"}, request=httpx.Request(method, url)))
    monkeypatch.setattr(social, "post_to_facebook_page", lambda *a: (_ for _ in ()).throw(AssertionError("no Page posts")))
    monkeypatch.setattr(social, "post_to_x", lambda t, l: (_ for _ in ()).throw(social.SocialError("X not set up")))
    monkeypatch.setattr(webbrowser, "open", lambda u: (_ for _ in ()).throw(AssertionError("no hand-off to the user")))
    shared = []
    monkeypatch.setattr(blog, "share_from_own_accounts",
                        lambda ctx, url, text, nets, shares, again=False, **kw: shared.append((url, text, nets)) or
                        ["Facebook: posted on your own account ✅", "X: posted on your own account ✅"])
    ctx.config["blog"].pop("facebook_share", None)
    desc = blog.BlogPublish(ctx).describe_call({"draft_id": pid})
    assert "your own Facebook (its share page, in my Edge window)" in desc and "Page" not in desc
    out = blog.BlogPublish(ctx).run(draft_id=pid)
    assert shared == [("https://myblog.blogspot.com/cedi.html", "Teaser", ["facebook", "x"])]
    assert "Facebook: posted on your own account" in out
    with pytest.raises(blog.SkillError, match="own profile"):
        blog.ShareToFacebook(ctx).run(message="hi")
