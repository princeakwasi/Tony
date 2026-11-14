"""Tony read 'X not set up: add X_API_KEY...' from his log and told the user the API keys were 'the permanent fix'.
Those lines belong to an unused API method: the user's sharing goes through the share pages from their own accounts."""
import pytest

from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills import blog


@pytest.mark.parametrize("q", ["share the Bryan Acheampong post on my Facebook and X", "share it on facebook and x",
                               "post it on my X", "why did the facebook share fail"])
def test_ordinary_sharing_never_offers_the_api_tools(memory, embedder, q):
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    names = [s.name for s in reg.select(q, 8)]
    assert "share_to_x" not in names and "share_to_facebook_page" not in names


def test_only_explicit_api_or_page_talk_offers_them(memory, embedder):
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    assert "share_to_facebook_page" in [s.name for s in reg.select("post this to my facebook page", 8)]
    assert "share_to_x" in [s.name for s in reg.select("post it with the X API", 8)]


def test_a_page_that_was_never_set_up_shares_on_their_own_profile(memory, monkeypatch):
    monkeypatch.delenv("FACEBOOK_PAGE_TOKEN", raising=False)
    ctx = SkillContext(config={"blog": {"facebook_share": "page", "facebook_page_id": ""}}, memory=memory, router=None)
    got = []
    monkeypatch.setattr(blog, "share_from_own_accounts",
                        lambda c, url, text, nets, shares, again=False, **kw: got.append(nets) or ["ok"])
    monkeypatch.setattr(blog.social, "post_to_facebook_page",
                        lambda *a, **k: pytest.fail("the unset Page API must not be used"))
    p = {"id": 1, "title": "T", "social": "teaser", "shares": "{}"}
    blog.BlogPublish(ctx)._share(p, "https://b/p", True, True, set())
    assert got and "facebook" in got[0]


def test_the_rule_is_back_in_the_blog_instructions():
    from jarvis.agent.prompts import topic_rules
    rules = " ".join(topic_rules({"share_blog_post"}).split())
    assert "needs no API keys, tokens or page IDs" in rules and "Never ask for those" in rules
