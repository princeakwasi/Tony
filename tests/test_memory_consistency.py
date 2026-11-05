import datetime as dt

import pytest

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.memory import MemoryStore
from jarvis.memory.reconcile import reconcile_facts
from jarvis.proactive import Proactive
from jarvis.skills import SkillContext
from jarvis.skills.memory_skills import Recall, Remember, ReplaceMemory, ReviewMemory


# ---------- store: supersede / related / history ----------
def test_supersede_hides_old_keeps_history(memory):
    old, _ = memory.upsert_fact("User lives in Accra.")
    new = memory.supersede_facts([old], "User lives in Kumasi.", source="explicit")
    active = [f["text"] for f in memory.list_facts()]
    assert active == ["User lives in Kumasi."] and new != old
    assert "User lives in Accra." in [f["text"] for f in memory.list_facts(include_inactive=True)]
    assert memory.relevant_facts("User lives")[0]["text"] == "User lives in Kumasi."
    assert memory.history_of(new)[0]["text"] == "User lives in Accra."


def test_related_facts_finds_same_topic(memory):
    memory.upsert_fact("User works as a nurse at Korle Bu hospital.")
    memory.upsert_fact("User's favourite food is jollof rice.")
    rel = memory.related_facts("User works as a doctor now.", threshold=0.4)
    assert rel and "nurse" in rel[0]["text"] and all("jollof" not in r["text"] for r in rel)


def test_kv_and_session_lifecycle(memory):
    assert memory.kv_get("k", "default") == "default"
    memory.kv_set("k", "v")
    assert memory.kv_get("k") == "v"
    sid = memory.new_session()
    memory.add_message(sid, "user", "let's talk about my farm startup")
    memory.add_message(sid, "assistant", "sure")
    memory.set_summary(sid, "Discussed the farm startup idea.")
    memory.end_session(sid)
    new = memory.new_session()
    assert memory.recent_summaries(exclude=new)[0]["summary"] == "Discussed the farm startup idea."
    assert memory.search_summaries("farm startup")[0]["summary"] == "Discussed the farm startup idea."


# ---------- reconcile ----------
def test_reconcile_supersedes_contradiction(memory):
    old, _ = memory.upsert_fact("User lives in Accra.")
    router = Router({"utility": [ScriptedLLM(['{"resolutions": [{"new": "User lives in Kumasi.", "supersedes": [%d]}]}' % old])]})
    res = reconcile_facts(memory, router, ["User lives in Kumasi."])
    assert res[0]["replaced"] == [old]
    assert [f["text"] for f in memory.list_facts()] == ["User lives in Kumasi."]


def test_reconcile_keeps_compatible_facts(memory):
    memory.upsert_fact("User likes tea.")
    router = Router({"utility": [ScriptedLLM(['{"resolutions": [{"new": "User likes coffee.", "supersedes": []}]}'])]})
    reconcile_facts(memory, router, ["User likes coffee."])
    assert sorted(f["text"] for f in memory.list_facts()) == ["User likes coffee.", "User likes tea."]


def test_reconcile_no_candidates_skips_model(memory):
    called = []

    class Spy(ScriptedLLM):
        def chat(self, *a, **k):
            called.append(1)
            return super().chat(*a, **k)

    router = Router({"utility": [Spy([])]})
    res = reconcile_facts(memory, router, ["User has a dog named Bingo."])  # nothing related yet
    assert res[0]["created"] and not called


def test_reconcile_survives_model_failure(memory):
    old, _ = memory.upsert_fact("User lives in Accra.")
    router = Router({"utility": [ScriptedLLM([ConnectionError("down")])]})
    res = reconcile_facts(memory, router, ["User lives in Tamale."])  # similar -> candidate -> model fails
    # falls back to keeping the new fact without wrongly superseding
    assert res[0]["replaced"] == [] and len(memory.list_facts()) == 2


# ---------- skills ----------
def test_remember_flags_related(memory):
    memory.upsert_fact("User lives in Accra.")
    ctx = SkillContext(memory=memory)
    out = Remember(ctx).run(fact="User lives in Kumasi.")
    assert "related to" in out and "Accra" in out


def test_replace_memory_skill(memory):
    old, _ = memory.upsert_fact("User studies at KNUST.")
    ctx = SkillContext(memory=memory)
    out = ReplaceMemory(ctx).run(old_ids=[old], new_fact="User graduated from KNUST and now works at MTN.")
    assert "replaced #%d" % old in out
    assert [f["text"] for f in memory.list_facts()] == ["User graduated from KNUST and now works at MTN."]
    with pytest.raises(Exception):
        ReplaceMemory(ctx).run(old_ids=[999], new_fact="x")


def test_review_memory_marks_done(memory):
    for i in range(3):
        memory.upsert_fact(f"User fact number {i} about something.")
    ctx = SkillContext(memory=memory)
    out = ReviewMemory(ctx).run()
    assert "what I remember" in out and memory.kv_get("last_memory_review") == dt.date.today().isoformat()


def test_recall_includes_session_summaries(memory):
    sid = memory.new_session()
    memory.set_summary(sid, "Planned the Kumasi farm marketplace launch.")
    memory.end_session(sid)
    memory.new_session()
    out = Recall(SkillContext(memory=memory)).run(query="farm marketplace")
    assert "Kumasi farm marketplace" in out


# ---------- proactive review ----------
def test_memory_review_offered_after_interval(memory):
    for i in range(6):
        memory.upsert_fact(f"User detail {i} is noted here.")
    now = dt.datetime.now().astimezone()
    p = Proactive(memory, config={"memory": {"review_days": 7}})
    assert not p._memory_review_due(now)  # first call starts the clock
    memory.kv_set("last_memory_review", (now.date() - dt.timedelta(days=8)).isoformat())
    assert p._memory_review_due(now)
    g = p.greeting(now.replace(hour=14))  # afternoon: no planning question in the way
    assert "review my memory" in g.lower() or "review them" in g


def test_memory_review_disabled_or_too_few(memory):
    now = dt.datetime.now().astimezone()
    memory.kv_set("last_memory_review", (now.date() - dt.timedelta(days=30)).isoformat())
    assert not Proactive(memory, config={"memory": {"review_days": 0}})._memory_review_due(now)
    memory.upsert_fact("only one fact.")
    assert not Proactive(memory, config={"memory": {"review_days": 7}})._memory_review_due(now)
