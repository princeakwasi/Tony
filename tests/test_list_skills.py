import os
import tempfile

from jarvis.llm.embed import Embedder
from jarvis.memory.store import MemoryStore
from jarvis.skills.base import SkillContext
from jarvis.skills.registry import SkillRegistry


def _reg():
    d = tempfile.mkdtemp()
    ctx = SkillContext(memory=MemoryStore(os.path.join(d, "m.db")), config={"self_extend": {"dir": d}})
    reg = SkillRegistry.discover(ctx, Embedder(None))
    ctx.registry = reg
    return reg


def test_list_skills_reports_the_real_total():
    reg = _reg()
    out = reg.get("list_skills").run()
    assert out.startswith(f"I have {len(reg.skills)} skills")
    assert "(0 self-written)" in out and "add_task" in out


def test_list_skills_area_detail():
    out = _reg().get("list_skills").run(area="money")
    assert "log_expense" in out and ":" in out


def test_how_many_skills_offers_list_skills():
    reg = _reg()
    for q in ("how many skills do you have", "what can you do", "list your abilities"):
        assert "list_skills" in [s.name for s in reg.select(q, 6)], q


def test_time_questions_get_the_clock_not_create_skill():
    reg = _reg()
    for q in ("what time is it", "what time is it in London", "what's the time", "time in Tokyo now"):
        names = [s.name for s in reg.select(q, 6)]
        assert "world_clock" in names and "create_skill" not in names, (q, names)


def test_create_skill_only_offered_when_asked_about_skills():
    reg = _reg()
    for q in ("create a skill that converts cedis to dollars", "can you write your own skills",
              "build yourself a new tool"):
        assert "create_skill" in [s.name for s in reg.select(q, 6)], q
    for q in ("remind me to call mum at 5pm", "what's the weather in Accra", "add a task: buy milk"):
        assert "create_skill" not in [s.name for s in reg.select(q, 6)], q
