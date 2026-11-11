import datetime as dt

from conftest import ScriptedLLM
from jarvis import channels
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry


def build(memory, embedder, replies):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 9)]})
    ctx = SkillContext(config={}, memory=memory, router=router)
    reg = SkillRegistry.discover(ctx, embedder)
    return Agent.from_config({"agent": {}}, router, reg, memory, channels.confirm, learn=False), llm


def test_a_restarted_tony_carries_on_the_conversation(memory, embedder):
    first, _ = build(memory, embedder, ["Nice. Which channel is it for?", "Got it, Story Hub."])
    first.run("I want to plan three YouTube videos this week")
    first.run("It's for my Story Hub channel")
    second, llm = build(memory, embedder, ["You said three videos for Story Hub."])   # a new process after an update
    assert len(second.history) == 4
    second.run("what were we just talking about?")
    sent = " ".join(m["content"] for m in llm.calls[0]["messages"])
    assert "three YouTube videos" in sent and "Story Hub channel" in sent


def test_old_conversations_are_not_dragged_in(memory, embedder):
    first, _ = build(memory, embedder, ["ok"])
    first.run("something from yesterday")
    old = (dt.datetime.now().astimezone() - dt.timedelta(hours=30)).isoformat(timespec="seconds")
    memory.db.execute("UPDATE messages SET ts=?", (old,))
    memory.db.commit()
    memory.set_summary(first.session_id, "Planned three Story Hub videos. Still open: write the script for video two.")
    memory.db.execute("UPDATE sessions SET started=?", (old,))
    memory.db.commit()
    second, llm = build(memory, embedder, ["hi"])
    assert second.history == []                       # the chat itself is too old to replay...
    second.run("what's pending?")
    sent = llm.calls[0]["messages"][0]["content"]
    assert "Still open: write the script for video two" in sent and "Your last conversation" in sent   # ...its summary isn't


def test_resume_can_be_turned_off(memory, embedder):
    first, _ = build(memory, embedder, ["ok"])
    first.run("hello")
    llm = ScriptedLLM(["x"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    a = Agent.from_config({"agent": {"resume_hours": 0, "resume_summary_days": 0}}, router, reg, memory, channels.confirm, learn=False)
    assert a.history == [] and a.summary == ""


def test_old_open_items_can_be_dropped_for_good(memory, embedder):
    from jarvis.skills.base import SkillContext
    from jarvis.skills.memory_skills import ClosePending
    first, _ = build(memory, embedder, ["ok"])
    first.run("hello")
    memory.set_summary(first.session_id, "Talked about the blog. Still open: resolve the file-path problem; "
                                         "finish the Story Hub video script.")
    memory.upsert_fact("The user's goal is to resolve file-path problems in Tony", "auto")
    memory.upsert_fact("The user lives in Kumasi", "auto")
    out = ClosePending(SkillContext(memory=memory)).run(about="file path")
    assert "dropped 1 open item(s) and 1 memory note(s)" in out
    s = memory.recent_summaries(limit=1)[0]["summary"]
    assert "file-path" not in s and "Still open: finish the Story Hub video script." in s
    assert [f["text"] for f in memory.list_facts()] == ["The user lives in Kumasi"]
    ClosePending(SkillContext(memory=memory)).run(all=True)
    assert memory.recent_summaries(limit=1)[0]["summary"].endswith("Still open: nothing.")
