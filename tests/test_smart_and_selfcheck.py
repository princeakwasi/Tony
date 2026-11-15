import re
import types

import pytest

from conftest import ScriptedLLM
from jarvis import channels
from jarvis.agent import Agent
from jarvis.agent.difficulty import assess
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry


@pytest.mark.parametrize("text,hard", [
    ("hi tony", False), ("thanks", False), ("what time is it", False), ("remind me to call mum at 5", False),
    ("what's the weather in Kumasi", False),
    ("write a blog post about the Black Stars' qualifiers", True),
    ("compare Groq and Gemini for my use and tell me which is better", True),
    ("help me plan my week so I finish the video and the blog", True),
    ("explain why my laptop gets slow when the offline model runs", True),
    ("what's the price? and when does it close?", True),
    ("word " * 70, True),
])
def test_difficulty(text, hard):
    assert assess(text)[0] is hard, text


def _agent(memory, embedder, chat, reasoning=None, smart=True):
    chains = {"chat": [chat], "utility": [ScriptedLLM(['{"facts": []}'] * 9)]}
    if reasoning:
        chains["reasoning"] = [reasoning]
    router = Router(chains)
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    return Agent.from_config({"agent": {"smart_routing": smart, "resume_hours": 0}}, router, reg, memory, channels.confirm, learn=False)


def test_hard_requests_use_the_reasoning_models(memory, embedder):
    chat, strong = ScriptedLLM(["Hi Sir!"], label="groq/fast"), ScriptedLLM(["Here's the plan…"], label="groq/strong")
    a = _agent(memory, embedder, chat, strong)
    assert a.run("hello") == "Hi Sir!" and a.last_role == "chat"
    assert a.run("help me plan my week so I finish the video and the blog") == "Here's the plan…"
    assert a.last_role == "reasoning" and len(chat.calls) == 1 and len(strong.calls) == 1


def test_smart_routing_can_be_switched_off_and_needs_a_reasoning_chain(memory, embedder):
    chat = ScriptedLLM(["a", "b"], label="groq/fast")
    a = _agent(memory, embedder, chat, ScriptedLLM(["x"], label="groq/strong"), smart=False)
    a.run("write a long essay about Ghana's history")
    assert a.last_role == "chat"
    b = _agent(memory, embedder, ScriptedLLM(["ok"], label="groq/fast"))
    b.run("write a long essay about Ghana's history")
    assert b.last_role == "chat"


class FakeErr(Exception):
    def __init__(self, status, msg="boom"):
        super().__init__(msg)
        self.status_code = status


def _app(chat_backends, tmp_path, cfg=None):
    router = Router({"chat": chat_backends})
    memory = types.SimpleNamespace()
    return types.SimpleNamespace(router=router, cfg=cfg or {"google": {"token": str(tmp_path / "no-token.json")}},
                                 memory=memory)


def test_self_check_reports_only_problems_in_the_morning(tmp_path, monkeypatch):
    from jarvis import selfcheck
    monkeypatch.setattr(selfcheck, "_blog", lambda app: [])
    monkeypatch.setattr(selfcheck, "_updates", lambda: [("OK", "Updates", "fine")])
    monkeypatch.setattr(selfcheck, "_disk", lambda: [("OK", "Disk", "50 GB free")])
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr("jarvis.repair.find", lambda app, ctx=None: [])    # nothing Tony can repair himself here
    good = _app([ScriptedLLM(["OK"], label="groq/a"), ScriptedLLM(["OK"], label="gemini/b")], tmp_path)
    said = []
    selfcheck.daily(good, said.append)
    assert said == []                                                       # nothing wrong: silence
    bad = _app([ScriptedLLM([FakeErr(401, "Invalid API key")], label="gemini/b"),
                ScriptedLLM([FakeErr(429, "rate limit")], label="groq/a")], tmp_path)
    selfcheck.daily(bad, said.append)
    assert len(said) == 1 and "Morning self-check: 3 thing(s)" in said[0] and "none of the online models answered" in said[0]
    assert "gemini/b rejects its key" in said[0] and "allowance is already used up" in said[0]


def test_disk_and_edited_files_are_flagged(monkeypatch, tmp_path):
    from jarvis import selfcheck, updater
    monkeypatch.setattr(selfcheck.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=2 * 2**30))
    assert selfcheck._disk()[0][0] == "FAIL"
    monkeypatch.setattr(updater, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(updater, "git", lambda root, *a, **k: (0, " M jarvis/cli.py"))
    assert "say 'fix it'" in selfcheck._updates()[0][2]


def test_health_check_on_demand_shows_everything(tmp_path, monkeypatch):
    from jarvis import selfcheck
    from jarvis.skills.meta import HealthCheck
    monkeypatch.setattr(selfcheck, "run_checks", lambda app: [("OK", "AI models", "groq answers"), ("WARN", "Disk", "6 GB free")])
    ctx = SkillContext(config={})
    ctx.app = object()
    out = HealthCheck(ctx).run()
    assert out.startswith("1 thing(s) need attention.") and "✅ AI models" in out and "⚠️ Disk" in out
    for q in ("are you ok?", "do a health check", "check yourself", "is everything working"):
        assert re.search(HealthCheck.direct, q, re.I), q


def test_speed_report_explains_and_frees_memory(memory, embedder, monkeypatch):
    import re

    from jarvis.llm import router as r
    from jarvis.skills.meta import SpeedReport
    monkeypatch.setattr(r, "ollama_loaded", lambda base="": [{"name": "qwen2.5:14b-instruct", "gb": 9.1},
                                                             {"name": "nomic-embed-text", "gb": 0.3}])
    unloaded = []
    monkeypatch.setattr(r, "ollama_unload", lambda name, base="": unloaded.append(name) or True)
    a = _agent(memory, embedder, ScriptedLLM(["hi"], label="groq/fast"))
    a.run("hello")
    a.timings.append({"total": 14.0, "prep": 0.5, "llm": 2.0, "llm_calls": 2, "tools": 11.5, "tool_names": ["search_files"],
                      "model": "groq/fast", "role": "chat", "at": "10:00"})
    ctx = SkillContext(config={})
    ctx.app = types.SimpleNamespace(agent=a)
    out = SpeedReport(ctx).run()
    assert unloaded == ["qwen2.5:14b-instruct"] and "unloaded it" in out           # the small search model stays
    assert "Slowest: 14.0s, mostly tools" in out and "search_files" in out
    assert re.search(SpeedReport.direct, "why are you so slow?", re.I)


def test_file_search_skips_huge_hidden_folders(tmp_path, monkeypatch):
    from jarvis.skills.files import SearchFiles
    (tmp_path / "AppData" / "deep").mkdir(parents=True)
    (tmp_path / "AppData" / "deep" / "budget.pdf").write_text("x")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "budget.pdf").write_text("x")
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "Budget 2026.pdf").write_text("x")
    ctx = SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)], "blocked_dirs": []}})
    monkeypatch.setattr("jarvis.skills.blog.desktop_dir", lambda: tmp_path / "Desktop")
    out = SearchFiles(ctx).run("budget*.pdf", path=str(tmp_path))
    assert out.strip().endswith("Budget 2026.pdf") and "AppData" not in out and ".venv" not in out
