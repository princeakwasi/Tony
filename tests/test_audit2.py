"""Bugs found in the second whole-project audit."""
import datetime as dt

import pytest

from jarvis.agent.parsing import coerce_args
from jarvis.timeparse import parse_when

NOW = dt.datetime(2026, 11, 12, 14, 30).astimezone()      # a Thursday afternoon


@pytest.mark.parametrize("text,expect", [
    ("tonight at 9", "Thu 12 Nov 21:00"), ("8.30pm", "Thu 12 Nov 20:30"), ("8.30 pm", "Thu 12 Nov 20:30"),
    ("20.30", "Thu 12 Nov 20:30"), ("this evening at 7", "Thu 12 Nov 19:00"), ("sunday 8", "Sun 15 Nov 08:00"),
    ("later today", "Thu 12 Nov 17:00"), ("12/11 at 8.30pm", "Thu 12 Nov 20:30"),
    # unchanged behaviour
    ("tomorrow 6pm", "Fri 13 Nov 18:00"), ("at 5", "Thu 12 Nov 17:00"), ("at 9", "Fri 13 Nov 09:00"),
    ("friday 3pm", "Fri 13 Nov 15:00"), ("18:00", "Thu 12 Nov 18:00")])
def test_times(text, expect):
    w = parse_when(text, NOW)
    assert w.has_time and f"{w.at:%a %d %b %H:%M}" == expect, text


@pytest.mark.parametrize("text,expect", [
    ("christmas", "Fri 25 Dec"), ("christmas eve", "Thu 24 Dec"), ("new year's day", "Fri 01 Jan"),
    ("next month", "Tue 01 Dec"), ("this weekend", "Sat 14 Nov"), ("next weekend", "Sat 21 Nov"),
    ("20.11", "Fri 20 Nov"), ("25/12", "Fri 25 Dec"), ("20 nov", "Fri 20 Nov")])
def test_dates(text, expect):
    assert f"{parse_when(text, NOW).at:%a %d %b}" == expect, text


def test_obvious_type_slips_are_fixed():
    props = {"n": {"type": "integer"}, "x": {"type": "number"}, "b": {"type": "boolean"}, "l": {"type": "array"},
             "s": {"type": "string"}}
    assert coerce_args(props, {"n": "5", "x": "2.5", "b": "yes", "l": "one", "s": "5"}) == \
        {"n": 5, "x": 2.5, "b": True, "l": ["one"], "s": "5"}
    assert coerce_args(props, {"l": '["a", "b"]', "n": 3.0}) == {"l": ["a", "b"], "n": 3}
    assert coerce_args(props, {"n": "five"}) == {"n": "five"}             # left for validation to report


def test_invented_arguments_are_ignored_not_crashing(memory, embedder):
    from conftest import ScriptedLLM, call
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillContext, SkillRegistry
    llm = ScriptedLLM([call("calculator", '{"expression": "2+3", "precision": "2"}'), "5"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    a = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    a.run("what is 2+3")
    result = llm.calls[1]["messages"][-1]["content"]
    assert "ERROR" not in result and "5" in result


def test_telegram_worker_survives_a_failing_job():
    import queue

    from jarvis.integrations.telegram import TelegramBot
    bot = TelegramBot.__new__(TelegramBot)
    bot.jobs = queue.Queue()

    def boom():
        raise RuntimeError("bad job")
    ran = []
    bot.jobs.put((1, boom))
    bot.jobs.put((1, lambda: ran.append(1)))
    assert bot.work_once(0.1) and bot.work_once(0.1) and ran == [1]


def test_daily_job_survives_unreadable_state(tmp_path):
    from jarvis.scheduler import DailyJob
    calls = []
    j = DailyJob("00:00", lambda: calls.append(1), tmp_path / "state", interval=0.05)
    j.due = lambda now=None: (_ for _ in ()).throw(OSError("disk"))       # every check fails
    j.start()
    import time
    time.sleep(0.2)
    j.due = lambda now=None: True
    j.mark = lambda now=None: None
    time.sleep(0.2)
    j.stop()
    assert calls                                                          # the thread kept going


def test_turns_kept_when_no_model_can_summarise(memory, embedder):
    from conftest import ScriptedLLM
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillContext, SkillRegistry
    router = Router({"chat": [ScriptedLLM(["ok"] * 5)], "utility": [ScriptedLLM([RuntimeError("busy")] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    a = Agent.from_config({"agent": {"resume_hours": 0, "history_char_budget": 50}}, router, reg, memory,
                          lambda d: True, learn=False)
    a.history = [{"role": "user", "content": "x" * 30}, {"role": "assistant", "content": "y" * 30}]
    a._compact_history()
    assert len(a.history) == 2                                            # nothing silently dropped


def test_bare_names_go_to_an_existing_folder(tmp_path, monkeypatch):
    from jarvis.skills import SkillContext
    from jarvis.skills.files import WriteFile
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Desktop").mkdir()
    ctx = SkillContext(config={"files": {"allowed_dirs": ["~/Documents", "~"]}}, memory=None, router=None)
    out = WriteFile(ctx).run(path="notes.txt", content="hi")
    assert (tmp_path / "notes.txt").read_text() == "hi" and "Documents" not in out   # ~/Documents doesn't exist


def test_favicon_is_not_a_404(memory, embedder):
    import httpx

    from jarvis.integrations.web import DashboardServer
    from test_web import make_app
    srv = DashboardServer(make_app(memory, embedder, ["x"]), "127.0.0.1", 0)
    srv.start()
    try:
        assert httpx.get(srv.url + "/favicon.ico", timeout=5).status_code == 204
    finally:
        srv.stop()
