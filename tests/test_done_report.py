"""After publishing and sharing, Tony always tells the user plainly that he's done, and where it went."""
import json

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, SkillRegistry, blog
from jarvis.skills.base import report, take_reports


def test_done_report_all_good():
    r = blog.done_report("Ghana Roundup", "https://b/1", ["Facebook: posted on your own account ✅",
                                                         "X: posted on your own account ✅"], published="live at https://b/1")
    text = take_reports(r)[1][0]
    assert text.startswith("✅ Done: “Ghana Roundup” is published on Blogger and shared on Facebook and X.")
    assert "• Blogger: live at https://b/1" in text and "• Facebook: posted" in text and "• X: posted" in text


def test_done_report_partial_says_what_failed():
    r = blog.done_report("Ghana Roundup", "https://b/1", [
        "Facebook: posted on your own account ✅",
        "X: you aren't signed in to X in my Edge window. I left its page open there: sign in once"])
    text = take_reports(r)[1][0]
    assert text.startswith("⚠️ “Ghana Roundup”: shared on Facebook, but not everything worked.")
    assert "• X: you aren't signed in" in text and "Link: https://b/1" in text


def test_nothing_shared():
    text = take_reports(blog.done_report("T", "u", ["Facebook: NOT posted (x)", "X: NOT posted (y)"]))[1][0]
    assert text.startswith("⚠️ “T” wasn't shared.")


def _agent(memory, embedder, replies, tool, result):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills[tool].run = lambda **k: result
    return Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False), llm


REPORT = report("✅ Done: “Ghana Roundup” is published on Blogger and shared on Facebook and X.\n• Blogger: live at https://b/1")


def test_reply_starts_with_the_report_and_keeps_the_rest(memory, embedder):
    a, llm = _agent(memory, embedder, [call("blog_publish", '{"draft_id": 1}'),
                                       "Draft #1 has been published to Blogger (https://b/1). 3 more drafts are waiting. "
                                       "What would you like me to do next?"],
                    "blog_publish", REPORT)
    out = a.run("publish one draft and share it")
    assert out.startswith("✅ Done: “Ghana Roundup” is published on Blogger and shared on Facebook and X.")
    assert out.endswith("3 more drafts are waiting.") and out.count("https://b/1") == 1     # news kept, echo + filler dropped
    assert "[[REPORT]]" not in llm.calls[1]["messages"][-1]["content"]          # the model sees clean text


def test_report_reaches_the_user_even_if_the_model_says_nothing_useful(memory, embedder):
    a, _ = _agent(memory, embedder, [call("share_blog_post", "{}"), "Shared it on Facebook and X for you."],
                  "share_blog_post", REPORT)
    assert a.run("share it") == take_reports(REPORT)[1][0]


def test_telegram_publish_button_shows_no_markers(memory, monkeypatch):
    from jarvis.integrations import telegram as tg
    sent = []
    bot = tg.TelegramBot.__new__(tg.TelegramBot)
    bot.app = type("A", (), {"cfg": {}, "memory": memory, "router": None})()
    bot.send = lambda chat, text, buttons=None: sent.append(text)
    monkeypatch.setattr(blog.BlogPublish, "run", lambda self, draft_id: REPORT)
    bot._publish(5, 1)
    assert sent[0].startswith("✅ Done:") and "[[" not in sent[0]


def test_publish_and_share_produce_the_report(memory, monkeypatch):
    import httpx
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "9"}}, memory=memory, router=None)
    pid = personal(memory).add_blog_draft(topic="t", title="Ghana Story", html="<p>x</p>", labels="[]",
                                          social="Teaser", warnings="")
    monkeypatch.setattr(blog, "google_auth", lambda cfg: type("G", (), {"headers": lambda self: {}})())
    monkeypatch.setattr(blog.httpx, "request", lambda method, url, **kw: httpx.Response(
        200, json={"id": "p1", "url": "https://b/1"}, request=httpx.Request(method, url)))
    monkeypatch.setattr(blog, "share_from_own_accounts", lambda c, url, text, nets, shares, again=False, **kw:
                        ["Facebook: posted on your own account ✅", "X: posted on your own account ✅"])
    out = blog.BlogPublish(ctx).run(draft_id=pid)
    text = take_reports(out)[1][0]
    assert text.startswith("✅ Done: “Ghana Story” is published on Blogger and shared on Facebook and X.")
