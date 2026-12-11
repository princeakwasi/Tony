"""'Search the news on X, save it to the Blogger folder and sync it to the Blogger site': Tony ran the news search, then
said "I don't have a tool for that part in this session". Two causes: blog_draft_post (which does all of it: searches,
writes, saves the file in the Blogger folder and the private draft in Blogger) wasn't among the tools offered for those
words, and a refusal AFTER some tool had run never got the "you can, here are more tools" retry."""
import re

import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.loop import lacks_tool
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry

TONYS_REPLY = ("I did the news search, but I haven't saved it to the Blogger folder or synced it to the Blogger site — I "
               "don't have a tool for that part in this session, so that part isn't done.")

ASKS = [
    "Search the latest news about the Ghana elections, save it to the Blogger folder and sync it to the Blogger site",
    "find news on Accra floods and save it in my blogger folder then sync to blogger",
    "Do a news search on Black Stars and put it in the Blogger folder and upload it to the Blogger site",
    "search the news about cocoa prices and save it to blogger",
    "get me today's top story and add it to my blog",
]
FOLLOW_UPS = ["now save it to the Blogger folder and sync it to the Blogger site",
              "put those results into blogger", "turn the news into a blog post draft"]


@pytest.fixture
def reg(memory, embedder):
    return SkillRegistry.discover(SkillContext(config={}, memory=memory), embedder)


@pytest.mark.parametrize("asked", ASKS + FOLLOW_UPS)
def test_the_tool_that_turns_news_into_a_blogger_draft_is_offered(reg, asked):
    assert "blog_draft_post" in [s.name for s in reg.select(asked, 6)]


@pytest.mark.parametrize("unrelated", ["what's the weather in Kumasi", "play some highlife music",
                                       "how many views did my blog get today", "open my downloads folder"])
def test_it_isnt_pinned_for_unrelated_requests(unrelated):
    from jarvis.skills.blog import BlogDraftPost
    assert not re.search(BlogDraftPost.triggers, unrelated, re.I)


def test_its_description_says_it_saves_to_the_folder_and_to_blogger():
    from jarvis.skills.blog import BlogDraftPost
    d = BlogDraftPost.description
    assert "Blogger folder" in d and "into Blogger as a private draft" in d and "no separate search" in d


def test_the_blog_rule_says_one_call_does_it_all():
    from jarvis.agent.prompts import topic_rules
    rule = topic_rules(["blog_draft_post"])
    assert "News into Blogger" in rule and "blog_draft_post" in rule and "only move drafts that already" in rule


def test_a_part_refusal_for_want_of_a_tool_is_recognised():
    assert lacks_tool(TONYS_REPLY)
    assert lacks_tool("I'm unable to save it to the Blogger folder.")
    assert lacks_tool("There's no tool to sync it.")
    for fine in ("Saved “Floods in Accra” as a draft in Blogger and in your Blogger folder.",
                 "I can't find any article about that today.", "Blogger refused the upload: quota reached."):
        assert not lacks_tool(fine), fine


def agent_with(memory, embedder, replies, drafted):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["web_search"].run = lambda **k: "1. Floods hit Accra (myjoyonline.com/floods)"
    reg.skills["blog_draft_post"].run = lambda **k: (drafted.append(k), "Draft #7 ready: “Floods hit Accra”. Text "
                                                     "file: Desktop/Blogger/007 - Floods hit Accra.txt. Saved in "
                                                     "Blogger as a private draft.")[1]
    return llm, Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)


def test_after_a_part_refusal_tony_finishes_the_rest_himself(memory, embedder):
    drafted = []
    llm, agent = agent_with(memory, embedder, [
        call("web_search", '{"query": "Accra floods news"}'),
        TONYS_REPLY,
        call("blog_draft_post", '{"topic": "Floods hit Accra", "source_urls": ["https://myjoyonline.com/floods"]}',
             id="c2"),
        "Done: “Floods hit Accra” is in your Blogger folder and saved in Blogger as a private draft."], drafted)
    answer = agent.run("search the news on the Accra floods and keep it for me")   # nothing here pins the blog tool
    retry = llm.calls[2]
    assert "did part of the request" in retry["messages"][-1]["content"]
    assert "blog_draft_post" in [t["function"]["name"] for t in retry["tools"]]
    assert drafted and drafted[0]["topic"] == "Floods hit Accra"
    assert "private draft" in answer and "don't have a tool" not in answer


def test_the_retry_happens_once_then_the_honest_answer_stands(memory, embedder):
    llm, agent = agent_with(memory, embedder, [
        call("web_search", '{"query": "Accra floods news"}'), TONYS_REPLY, TONYS_REPLY], [])
    answer = agent.run("search the news on the Accra floods and keep it for me")
    assert len(llm.calls) == 3 and "that part isn't done" in answer
