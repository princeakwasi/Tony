"""A draft a little below the originality minimum doesn't stop publishing: Tony rewords the passages that match a
source, re-checks, updates the Blogger draft, and publishes (and shares). Only if that fails does he redraft it,
and he never asks the user to edit it."""
import json

import pytest

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, blog
from jarvis.skills.base import SkillError, take_reports

SOURCE = ("lionel messi has won the mls golden boot for the second consecutive season after scoring twice in the "
          "final match of the regular season for inter miami on saturday night in front of a sold out crowd. ") * 3
OWN = ("<p>Messi's season with Inter Miami ended with another individual prize, and it arrived in style. Supporters "
       "packed the stadium to watch the Argentine close the campaign, and he did not disappoint them at all.</p>"
       "<h2>What it means</h2><p>Few players have dominated a league this quickly after arriving, which says a great "
       "deal about his quality and about how the club has built its attack around his movement and passing.</p>")
COPIED = ("<p>Lionel Messi has won the MLS Golden Boot for the second consecutive season after scoring twice in the "
          "final match of the regular season for Inter Miami.</p>")
REWORDED = ("<p>For a second year running, the league's top scoring prize belongs to Messi, who found the net twice "
            "as Inter Miami wrapped up their regular season.</p>")


@pytest.fixture
def ctx(memory, tmp_path, monkeypatch):
    c = SkillContext(memory=memory, config={"python": {"workdir": str(tmp_path)}, "blog": {"blogger_blog_id": "9"}},
                     router=None)
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: SOURCE)
    shared = []
    monkeypatch.setattr(blog, "share_from_own_accounts", lambda c, url, text, nets, shares, again=False, **kw:
                        shared.append(tuple(nets)) or [f"{blog.NETWORK_NAMES[n]}: posted on your own account ✅" for n in nets])
    c.shared = shared
    return c


def draft(ctx, remote=""):
    html = COPIED + OWN
    copied, score = blog.copy_check(html, [SOURCE])
    assert score < 97 and copied
    pd = personal(ctx.memory)
    pid = pd.add_blog_draft(topic="Messi Golden Boot", title="Messi wins second straight MLS Golden Boot", html=html,
                            labels="[]", social="Messi does it again", sources=json.dumps(["https://espn/x"]),
                            originality=score, warnings=f"{score}% original; {len(copied)} passage(s) still match a source word-for-word")
    if remote:
        pd.update_blog_post(pid, remote_id=remote)
    return pid, score


def blogger(monkeypatch, live_html=None):
    calls = []

    def req(ctx, method, path, **kw):
        calls.append((method, path, kw.get("json")))
        if method == "GET":
            return {"status": "DRAFT", "content": live_html}
        return {"url": "https://b/messi"}
    monkeypatch.setattr(blog, "blogger_request", req)
    return calls


def test_rewords_then_publishes_and_shares(ctx, monkeypatch):
    pid, before = draft(ctx)
    calls = blogger(monkeypatch)
    ctx.router = Router({"chat": [ScriptedLLM([REWORDED + OWN])]})
    p = blog.BlogPublish(ctx)
    assert "I'll reword the 1 passage that match a source first, then publish" in p.describe_call({"draft_id": pid})
    text = take_reports(p.run(draft_id=pid, share_x=False))[1][0]
    assert text.startswith("✅ Done: “Messi wins second straight MLS Golden Boot” is published on Blogger and shared on Facebook and X.")
    assert f"Originality: reworded the passages that matched a source ({before}% → 100.0% original)" in text
    post = personal(ctx.memory).get_blog_post(pid)
    assert post["status"] == "published" and post["originality"] == 100.0 and "second year running" in post["html"]
    assert calls[-1][0] == "POST" and "second year running" in calls[-1][2]["content"]      # the reworded text went live
    assert ctx.shared == [("facebook", "x")]                         # sharing stays on, even with share_x=False


def test_blogger_draft_is_updated_before_it_is_published(ctx, monkeypatch):
    pid, _ = draft(ctx, remote="r7")
    calls = blogger(monkeypatch, live_html=COPIED + OWN)
    ctx.router = Router({"chat": [ScriptedLLM([REWORDED + OWN])]})
    blog.BlogPublish(ctx).run(draft_id=pid)
    assert [(m, path) for m, path, _ in calls] == [("GET", "/posts/r7"), ("PATCH", "/posts/r7"), ("POST", "/posts/r7/publish")]
    assert "second year running" in calls[1][2]["content"]


def test_still_too_close_means_redraft_not_ask_the_user(ctx, monkeypatch):
    pid, _ = draft(ctx)
    calls = blogger(monkeypatch)
    ctx.router = Router({"chat": [ScriptedLLM([COPIED + OWN, COPIED + OWN])]})       # the model doesn't manage it
    with pytest.raises(SkillError, match="still only .* after I reworded the matching passages.*blog_fix_drafts.*don't ask the user"):
        blog.BlogPublish(ctx).run(draft_id=pid)
    assert not [c for c in calls if c[0] == "POST"] and personal(ctx.memory).get_blog_post(pid)["status"] == "draft"


def test_sources_that_cant_be_reread_are_explained(ctx, monkeypatch):
    pid, _ = draft(ctx)
    blogger(monkeypatch)
    monkeypatch.setattr(blog.FetchPage, "run", lambda self, url, max_chars: "")
    ctx.router = Router({"chat": [ScriptedLLM([])]})
    with pytest.raises(SkillError, match="couldn't be re-read"):
        blog.BlogPublish(ctx).run(draft_id=pid)


def test_always_share_can_be_turned_off(ctx, monkeypatch):
    pid, _ = draft(ctx)
    blogger(monkeypatch)
    ctx.config["blog"]["always_share"] = False
    ctx.router = Router({"chat": [ScriptedLLM([REWORDED + OWN])]})
    blog.BlogPublish(ctx).run(draft_id=pid, share_facebook=False, share_x=False)
    assert ctx.shared == []
