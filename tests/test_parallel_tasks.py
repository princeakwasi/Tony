"""Tony doing several things at once: tasks run side by side and each reports back; each has its own browser tab and
its own 'what the user asked'; the screen is taken in turns; a task can be stopped; a Telegram message sent while
he's busy runs alongside instead of waiting."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis import channels, jobs
from jarvis.agent import Agent
from jarvis.agent.leases import DESKTOP, Lease
from jarvis.integrations import browser as br
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillContext as SC
from jarvis.skills.tasks_parallel import StartTasks, StopTask, TaskStatus


class SlowLLM:
    """Answers each instruction after `delay` seconds, and records when each call ran (to prove they overlap)."""
    label = "fake/model"

    def __init__(self, delay=0.4):
        self.delay, self.spans, self.lock = delay, [], threading.Lock()

    def chat(self, messages, tools=None, stream_cb=None, temperature=0.3, json_mode=False):
        from jarvis.llm.client import AssistantMessage
        t0 = time.monotonic()
        time.sleep(self.delay)
        asked = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        with self.lock:
            self.spans.append((t0, time.monotonic()))
        r = AssistantMessage(content=f"Finished: {asked}")
        r.provider, r.model = "fake", "model"
        return r


def make_app(memory, embedder, llm, cfg=None):
    router = Router({"chat": [llm]})
    ctx = SkillContext(config=cfg or {}, memory=memory, router=router)
    reg = SkillRegistry.discover(ctx, embedder)
    app = SimpleNamespace(cfg=cfg or {}, router=router, registry=reg, memory=memory, lock=threading.Lock())
    app.agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    ctx.app = app
    said = []
    app.runtime = SimpleNamespace(say=lambda m, **k: said.append(m))
    return app, said


def wait_for(cond, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_tasks_run_at_the_same_time_and_each_reports_back(memory, embedder):
    llm = SlowLLM(0.5)
    app, said = make_app(memory, embedder, llm)
    out = StartTasks(app.registry.skills["start_tasks"].ctx).run(
        tasks=["check my blog stats", "find three trending topics", "list my reminders"])
    assert "task 1: check my blog stats" in out and "side by side" in out
    assert wait_for(lambda: len(said) == 3)
    assert all(m.startswith("✅ Task") for m in said) and any("Finished: find three trending topics" in m for m in said)
    starts = sorted(s for s, _ in llm.spans)
    ends = sorted(e for _, e in llm.spans)
    assert starts[2] < ends[0]                                    # all three were thinking at the same time
    assert "done" in TaskStatus(app.registry.skills["task_status"].ctx).run()


def test_more_tasks_than_slots_wait_their_turn(memory, embedder):
    llm = SlowLLM(0.3)
    app, said = make_app(memory, embedder, llm, {"tasks": {"max_parallel": 1}})
    js = jobs.for_app(app)
    for t in ("one thing to do", "another thing to do"):
        js.start(t)
    assert wait_for(lambda: len(said) == 2)
    (a0, a1), (b0, b1) = sorted(llm.spans)
    assert b0 >= a1 - 0.01                                        # one slot: the second waited


def test_a_task_can_be_stopped(memory, embedder):
    class Steps:
        label = "fake/steps"

        def __init__(self):
            self.n = 0

        def chat(self, messages, tools=None, **k):
            from jarvis.llm.client import AssistantMessage, ToolCall
            self.n += 1
            time.sleep(0.15)
            r = AssistantMessage(tool_calls=[ToolCall(f"c{self.n}", "calculator", json.dumps({"expression": f"{self.n}+1"}))])
            r.provider, r.model = "fake", "model"
            return r
    app, said = make_app(memory, embedder, Steps())
    job = jobs.for_app(app).start("keep calculating things for a long time")
    assert wait_for(lambda: job.status == "running")
    time.sleep(0.2)
    assert "Stopping task 1" in StopTask(app.registry.skills["stop_task"].ctx).run(which="1")
    assert wait_for(lambda: said and said[0].startswith("⏹ Task 1"))
    assert "Stopped, as you asked" in said[0]


def test_a_task_cannot_start_more_tasks(memory, embedder):
    app, _ = make_app(memory, embedder, SlowLLM(0))
    token = jobs.CURRENT.set(jobs.Job(9, "x", "x"))
    try:
        from jarvis.skills.base import SkillError
        with pytest.raises(SkillError, match="already one of the background tasks"):
            StartTasks(app.registry.skills["start_tasks"].ctx).run(tasks=["a"])
    finally:
        jobs.CURRENT.reset(token)


def test_questions_from_a_task_are_labelled(memory, embedder):
    asked = []
    inner = SimpleNamespace(confirm=lambda d: asked.append(d) or True, ask=lambda q, o: asked.append(q),
                            send_file=lambda p, c: asked.append(c) or "Telegram")
    ch = jobs.JobChannel(inner, jobs.Job(2, "publish my posts", "publish my posts"))
    ch.confirm("publish draft #3")
    ch.send_file("/x.png", "Blogger stats")
    assert asked == ["[Task 2: publish my posts] publish draft #3", "[Task 2: publish my posts] Blogger stats"]


# ---- separated: what the user asked, the browser tab, the screen ---------------------------------------------------

def test_each_task_keeps_its_own_what_the_user_asked():
    ctx, seen = SC(), {}

    def task(name):
        ctx.user_text = f"close the {name} window"
        time.sleep(0.05)
        seen[name] = ctx.user_text
    ts = [threading.Thread(target=task, args=(n,)) for n in ("notepad", "paint")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert seen == {"notepad": "close the notepad window", "paint": "close the paint window"}


class Page:
    def __init__(self, url):
        self.url = url

    def title(self):
        return "t"

    def bring_to_front(self):
        pass

    def inner_text(self, sel):
        return "text"

    def goto(self, url, **k):
        self.url = url

    def is_closed(self):
        return False


class Ctx:
    def __init__(self):
        self.pages = [Page("https://mail.google.com/")]

    def new_page(self):
        self.pages.append(Page("about:blank"))
        return self.pages[-1]


def test_each_task_browses_in_its_own_tab():
    c = Ctx()
    b = br.Browser("/tmp/x", mode="edge", page=c.pages[0], run=lambda f: f())
    b._fake_ctx = c
    b.goto("https://www.blogger.com/blog/stats/week/1")             # the conversation's tab
    tok = br.LANE.set("task-1")
    try:
        b.goto("https://trends.google.com/")                         # a task: NOT the conversation's tab
    finally:
        br.LANE.reset(tok)
    urls = [p.url for p in c.pages]
    assert urls == ["https://mail.google.com/", "https://www.blogger.com/blog/stats/week/1", "https://trends.google.com/"]
    assert b._call(lambda p: p.url) == "https://www.blogger.com/blog/stats/week/1"   # main lane untouched
    b.release_lane("task-1")
    tok = br.LANE.set("task-2")
    try:
        b.goto("https://x.com/")                                     # a finished task's tab is reused, not a new one
    finally:
        br.LANE.reset(tok)
    assert len(c.pages) == 3


def test_the_screen_is_taken_in_turns():
    lease, order = Lease("screen"), []
    a, b = object(), object()
    assert lease.acquire(a, "task 1")
    waited = []

    def second():
        lease.acquire(b, "task 2", on_wait=waited.append)
        order.append("b")
        lease.release(b)
    t = threading.Thread(target=second)
    t.start()
    time.sleep(0.2)
    order.append("a done")
    lease.release(a)
    t.join(5)
    assert order == ["a done", "b"] and waited == ["task 1"]
    assert not Lease("x").acquire(a) is False and Lease("y").acquire(a, timeout=0)


def test_a_desktop_tool_waits_for_the_screen_and_frees_it_after(memory, embedder):
    llm = ScriptedLLM([call("keyboard_input", json.dumps({"text": "hello"})), "Typed it."])
    router = Router({"chat": [llm]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["keyboard_input"].run = lambda **k: "typed"
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    other = object()
    assert DESKTOP.acquire(other, "task 4 (fill the form)")
    threading.Timer(0.3, lambda: DESKTOP.release(other)).start()
    progress = []
    assert agent.run("type hello in the open window", progress=progress.append) == "Typed it."
    assert any("waiting for the screen (task 4 (fill the form) is using it)" in p for p in progress)
    assert DESKTOP.holder is None                                     # released when the turn ended


# ---- Telegram: a message while busy runs alongside; 'stop' stops ----------------------------------------------------

def test_telegram_message_while_busy_runs_alongside_and_stop_stops(memory, embedder, monkeypatch):
    from jarvis.integrations import telegram as tg
    app, _ = make_app(memory, embedder, SlowLLM(0))
    bot = tg.TelegramBot.__new__(tg.TelegramBot)
    bot.app, sent = app, []
    bot.send = lambda chat, text, buttons=None: sent.append(text)
    started = []
    monkeypatch.setattr(jobs.Jobs, "start", lambda self, text, title="", origin=None, say=None:
                        started.append(text) or jobs.Job(5, text, text))
    bot._busy_since = 0.0
    assert not bot._while_busy(1, "check my stats")                     # not busy: the normal queue
    bot._busy_since = time.time() - 10
    assert bot._while_busy(1, "check my stats") and started == ["check my stats"] and "task 5" in sent[-1]
    assert bot._while_busy(1, "stop") and app.agent.stop_flag.is_set() and started == ["check my stats"]
    app.cfg["tasks"] = {"while_busy": False}
    assert not bot._while_busy(1, "another thing")
