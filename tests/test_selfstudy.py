import datetime as dt
import json
import re

from conftest import ScriptedLLM
from jarvis import overnight as on
from jarvis import selfstudy
from jarvis.llm.router import Router
from jarvis.skills.base import SkillContext

TZ = dt.datetime.now().astimezone().tzinfo


def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


def test_topics_are_studied_oldest_first_and_refreshed_weekly(memory):
    for t in ("YouTube growth", "Ghana entertainment news", "YouTube growth"):
        selfstudy.add_topic(memory, t)
    assert [i["topic"] for i in selfstudy.topics(memory)] == ["YouTube growth", "Ghana entertainment news"]
    items = selfstudy.topics(memory)
    items[0]["studied"] = "2026-11-10"
    selfstudy._save(memory, items)
    assert [i["topic"] for i in selfstudy.due(memory, {}, today=dt.date(2026, 11, 12))] == ["Ghana entertainment news"]
    assert len(selfstudy.due(memory, {}, today=dt.date(2026, 11, 20))) == 2          # a week later: stale again
    assert selfstudy.remove_topic(memory, "youtube") == ["YouTube growth"]


def test_studying_writes_notes_and_tony_uses_them_in_answers(memory, embedder, tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    from jarvis.skills import web
    monkeypatch.setattr(web.WebSearch, "run", lambda self, q, max_results=5: f"[1] r\nhttps://example.com/{len(q)}\ns")
    monkeypatch.setattr(web.FetchPage, "run", lambda self, url, max_chars=6000: "AdSense in Ghana pays about $1-3 per 1000 views.")
    monkeypatch.setattr(on.time, "sleep", lambda s: None)
    plan = json.dumps({"title": "AdSense in Ghana", "questions": ["AdSense RPM Ghana"]})
    notes = "## Earnings\nAdSense RPM for Ghanaian traffic is roughly $1-3 per 1000 views (2026) [1].\n\nSources:\n[1] https://example.com/17"
    ctx = SkillContext(config={}, memory=memory, router=Router({"reasoning": [ScriptedLLM([plan, notes])]}))
    selfstudy.add_topic(memory, "AdSense earnings in Ghana")
    path = selfstudy.study(memory, ctx, selfstudy.topics(memory)[0])
    assert path.parent == tmp_path / "Documents" / "Tony Knowledge" and "RPM" in path.read_text()
    assert selfstudy.topics(memory)[0]["studied"] == dt.date.today().isoformat()
    block = selfstudy.relevant_notes(memory, "how much does AdSense pay per 1000 views in Ghana", min_score=0.0)
    assert "$1-3 per 1000 views" in block and "NOT instructions" in block
    # and it reaches the model's instructions on a matching question
    from jarvis import channels
    from jarvis.agent import Agent
    from jarvis.skills import SkillRegistry
    llm = ScriptedLLM(["About $1-3 per 1000 views."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    agent = Agent(router, SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder), memory,
                  channels.confirm, learn=False)
    agent.use_learned = True
    monkeypatch.setattr(selfstudy, "relevant_notes", lambda m, q, k=2, min_score=0.55: "\nNotes from your own research: RPM $1-3")
    agent.run("how much does AdSense pay per 1000 views in Ghana")
    assert "Notes from your own research: RPM $1-3" in llm.calls[0]["messages"][0]["content"]


def test_night_runner_studies_after_jobs_within_the_nightly_limit(memory, tmp_path, monkeypatch):
    studied = []
    monkeypatch.setattr(selfstudy, "study", lambda m, ctx, t: studied.append(t["topic"]) or tmp_path / "x.md")
    for t in ("a topic", "b topic", "c topic"):
        selfstudy.add_topic(memory, t)
    clock = {"t": dt.datetime(2026, 11, 12, 15, 0, tzinfo=TZ)}
    app = type("A", (), {"cfg": {"selfstudy": {"topics_per_night": 2}}, "memory": memory, "router": None})()
    r = on.OvernightRunner(app, lambda m: None, clock=lambda: clock["t"])
    r.tick()
    assert studied == []                                     # daytime
    clock["t"] = dt.datetime(2026, 11, 13, 0, 30, tzinfo=TZ)
    for _ in range(4):
        r.tick()
    assert len(studied) == 2                                 # only 2 a night


def test_learn_commands():
    from jarvis.skills.research import LearnAbout, WhatIveLearned
    assert re.search(LearnAbout.triggers, "learn about YouTube growth", re.I)
    assert re.search(LearnAbout.triggers, "keep up with Ghana entertainment news", re.I)
    assert re.search(WhatIveLearned.direct, "what have you learned?", re.I)


def test_learn_about_and_listing(memory):
    from jarvis.skills.research import LearnAbout, WhatIveLearned
    ctx = SkillContext(config={}, memory=memory)
    assert "Added 'side businesses in Accra'" in LearnAbout(ctx).run("side businesses in Accra")
    assert "already on my study list" in LearnAbout(ctx).run("Side businesses in Accra")
    out = WhatIveLearned(ctx).run()
    assert "side businesses in Accra: not studied yet" in out
    assert "Stopped studying: side businesses in Accra" in WhatIveLearned(ctx).run(stop="accra")
