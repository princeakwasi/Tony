import pytest

from jarvis.config import load_config
from jarvis.llm.router import build_router
from jarvis.skills import SkillContext, SkillError
from jarvis.skills.mode import SetModelMode


class FakeClient:
    def __init__(self, label):
        self.label = label
        self.provider = label.split("/")[0]


def make_router(online=True, offline=True):
    from jarvis.llm.router import Router
    r = Router({})
    r._modes = {
        "online": {"chat": [FakeClient("groq/llama")] if online else [], "utility": [FakeClient("groq/small")]},
        "offline": {"chat": [FakeClient("ollama/qwen")] if offline else [], "utility": [FakeClient("ollama/small")]},
    }
    r.set_mode("online")
    return r


def test_set_mode_swaps_chains_in_place():
    r = make_router()
    chains_ref = r.chains
    r.set_mode("offline")
    assert r.mode == "offline" and r.describe()["chat"] == ["ollama/qwen"]
    r.set_mode("online")
    assert r.mode == "online" and r.describe()["chat"] == ["groq/llama"]
    with pytest.raises(ValueError):
        r.set_mode("sideways")


def test_build_router_from_config_has_both_modes():
    cfg = load_config()
    r = build_router(cfg, offline=False)
    assert set(r._modes) == {"online", "offline"} and r.mode == "online"
    assert r._modes["offline"]["chat"][0].provider == "ollama"
    r2 = build_router(cfg, offline=True)
    assert r2.mode == "offline"


def test_skill_switches_and_reports(memory):
    ctx = SkillContext(memory=memory, router=make_router())
    skill = SetModelMode(ctx)
    assert skill.always_offer
    assert "Currently online" in skill.run(mode="status")
    out = skill.run(mode="offline")
    assert "Switched to offline" in out and "ollama/qwen" in out and "Ollama is running" in out
    assert ctx.router.mode == "offline"
    assert "Already in offline" in skill.run(mode="offline")
    back = skill.run(mode="online")
    assert "Switched to online" in back and "groq/llama" in back


def test_skill_refuses_unavailable_mode(memory):
    ctx = SkillContext(memory=memory, router=make_router(online=False))
    ctx.router.set_mode("offline")
    with pytest.raises(SkillError, match="cloud models"):
        SetModelMode(ctx).run(mode="online")
    ctx2 = SkillContext(memory=memory, router=make_router(offline=False))
    with pytest.raises(SkillError, match="local model"):
        SetModelMode(ctx2).run(mode="offline")
