"""When the user doesn't answer (asleep, away): ordinary actions go ahead after the set time and the reply says so;
a short never-list always waits for a real yes; Tony fixes his own machinery by himself and reports after."""
import datetime as dt
import json
import time
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis import autonomy, channels, repair
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.repair import Problem
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.autonomy_skill import MyAutonomy


class Silent:
    """A conversation where nobody answers (the user is asleep)."""
    def __init__(self, answer=None):
        self.asked, self.answer = [], answer

    def confirm(self, desc):
        self.asked.append(("confirm", desc))
        return bool(self.answer)

    def confirm_timed(self, desc, seconds, ring=True):
        self.asked.append(("timed", desc, seconds, ring))
        return self.answer

    def ask(self, q, o):
        return None


def _agent(memory, embedder, chat, cfg):
    llm = ScriptedLLM(list(chat))
    router = Router({"chat": [llm]})
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory, router=router), embedder)
    ran = []
    for n in ("click_on_screen", "uninstall_app", "blog_publish"):
        reg.skills[n].run = lambda _n=n, **k: ran.append(_n) or f"{_n} done."
    reg.skills["click_on_screen"].precheck = lambda a: None
    agent = Agent.from_config({**cfg, "agent": {"resume_hours": 0, "top_k_skills": 1}}, router, reg, memory,
                              channels.confirm, learn=False)
    return agent, ran


@pytest.fixture
def silent():
    ch = Silent()
    channels.use(ch)
    yield ch
    channels.use(None)


def test_an_ordinary_action_goes_ahead_when_nobody_answers_and_the_reply_says_so(memory, embedder, silent):
    agent, ran = _agent(memory, embedder, [call("click_on_screen", json.dumps({"target": "the Stats link",
                                                                               "window": "edge"})),
                                           "Clicked Stats."], {"autonomy": {"no_answer_minutes": 7}})
    out = agent.run("click the Stats link in my Edge window")
    assert ran == ["click_on_screen"] and silent.asked[0][0] == "timed" and silent.asked[0][2] == 7 * 60
    assert silent.asked[0][3] is False                                     # it doesn't ring them for this
    assert out.startswith("⏰ You didn't answer, so I went ahead") and "click the Stats link" in out


def test_the_never_list_waits_for_a_real_yes(memory, embedder, silent):
    agent, ran = _agent(memory, embedder, [call("uninstall_app", json.dumps({"app": "Zoom"})),
                                           "I didn't uninstall Zoom: you didn't approve it."], {})
    agent.run("uninstall zoom from my laptop")
    assert ran == [] and silent.asked[0][0] == "confirm"


def test_a_no_is_still_a_no(memory, embedder):
    ch = Silent(answer=False)
    channels.use(ch)
    try:
        agent, ran = _agent(memory, embedder, [call("click_on_screen", json.dumps({"target": "OK"})), "Okay."], {})
        agent.run("click OK on the screen")
    finally:
        channels.use(None)
    assert ran == []


def test_switched_off_means_always_wait(memory, embedder, silent):
    agent, ran = _agent(memory, embedder, [call("click_on_screen", json.dumps({"target": "OK"})), "Okay."],
                        {"autonomy": {"when_no_answer": "wait"}})
    agent.run("click OK on the screen")
    assert ran == [] and silent.asked[0][0] == "confirm"


@pytest.mark.parametrize("name,desc,ok", [
    ("click_on_screen", "click the Stats link in edge", True),
    ("blog_publish", "publish draft #3 and share it on your Facebook and X", True),
    ("click_on_screen", "click the Delete button in Blogger", False),
    ("keyboard_input", "press alt+f4", False),
    ("send_screenshot", "open the command line, run  dir  in it", False),
    ("run_shell", "run a PowerShell command", False),
    ("browser_click", "click 'Pay now'", False)])
def test_what_may_go_ahead(name, desc, ok):
    assert autonomy.may_proceed(autonomy.settings({}), name, desc, {})[0] is ok


def test_quiet_hours():
    s = autonomy.settings({"autonomy": {"quiet_hours": "23:00-07:00"}})
    assert autonomy.quiet_now(s, dt.datetime(2026, 1, 1, 2, 0)) and not autonomy.quiet_now(s, dt.datetime(2026, 1, 1, 12, 0))
    assert not autonomy.quiet_now(autonomy.settings({}))


# ---- self-repair while nobody is there ----------------------------------------------------------------------------

def prob(pid, safe, state):
    def apply():
        state[pid] = "fixed"
        return f"fixed {pid}"
    return Problem(pid, pid.split(".")[0].title(), f"{pid} is broken", fix=f"fix {pid}", apply=apply,
                   still=lambda: state.get(pid) != "fixed", safe=safe)


def test_own_problems_are_fixed_without_asking_the_others_asked(monkeypatch):
    st = {}
    own, theirs = prob("telegram.down", True, st), prob("blog.empty_drafts", False, st)
    said, asked = [], []
    app = SimpleNamespace(cfg={}, memory=None)
    assert repair.offer(app, said.append, ask=lambda t: asked.append(t) or None, problems=[own, theirs]) == "told"
    assert st == {"telegram.down": "fixed"} and "fixed these by myself" in said[0]
    assert "blog.empty_drafts" not in st and "blog.empty_drafts is broken" in asked[0] and "Telegram" not in asked[0]


def test_the_half_hourly_pass_fixes_reports_and_does_not_nag(memory, monkeypatch):
    st = {}
    ps = [prob("telegram.down", True, st), prob("blog.empty_drafts", False, st)]
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [p for p in ps if st.get(p.id) != "fixed"])
    app = SimpleNamespace(cfg={}, memory=memory)
    said = []
    repair.background(app, said.append)
    assert st["telegram.down"] == "fixed" and any("by myself" in m for m in said)
    assert any("blog.empty_drafts is broken" in m and "fix them" in m for m in said) and "blog.empty_drafts" not in st
    said.clear()
    repair.background(app, said.append)                               # half an hour later: nothing new to say
    assert said == []


def test_a_fix_that_keeps_failing_stops_after_three_tries(memory, monkeypatch):
    tries = []
    p = Problem("browser.edge_closed", "Browser", "closed", fix="open it", apply=lambda: tries.append(1) or "opened",
                still=lambda: True, safe=True)
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [p])
    app, said = SimpleNamespace(cfg={}, memory=memory), []
    for _ in range(5):
        repair.background(app, said.append)
    assert len(tries) == 3 and any("keeps coming back" in m for m in said)


def test_ask_mode_never_fixes_unasked(memory, monkeypatch):
    st = {}
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [prob("telegram.down", True, st)])
    repair.background(SimpleNamespace(cfg={"autonomy": {"self_repair": "ask"}}, memory=memory), lambda m: None)
    assert st == {}


def test_edge_is_reopened_unasked_only_when_a_job_needs_it(memory, monkeypatch):
    from jarvis import watchers
    from jarvis.integrations import browser as br
    monkeypatch.setattr(br, "debug_port_up", lambda port: False)
    app = SimpleNamespace(cfg={"browser": {"mode": "edge"}}, memory=memory)
    [p] = repair._browser(app, SkillContext(config=app.cfg, memory=memory))
    assert not p.safe                                                   # you may have closed it on purpose
    watchers.save(memory, [{"id": "a", "status": "active"}])
    [p] = repair._browser(app, SkillContext(config=app.cfg, memory=memory))
    assert p.safe and "a page you asked me to watch" in p.what


def test_the_switch(memory, monkeypatch):
    saved = {}
    monkeypatch.setattr("jarvis.config.set_user_setting", lambda k, v: saved.update({k: v}))
    ctx = SkillContext(config={}, memory=memory)
    out = MyAutonomy(ctx).run(action="off")
    assert "always wait for your answer" in out and saved["autonomy.when_no_answer"] == "wait"
    out = MyAutonomy(ctx).run(action="on", minutes=20, quiet_hours="23:00-07:00")
    assert "within 20 minutes" in out and "Quiet hours 23:00-07:00" in out and ctx.config["autonomy"]["self_repair"] == "auto"


def test_typed_settings_never_crash_the_approval_path():
    # `jarvis set autonomy.no_answer_minutes 15 mins` stores the string "15 mins": float() of it used to raise
    # inside every approval (and killed the self-repair thread)
    s = autonomy.settings({"autonomy": {"no_answer_minutes": "15 mins", "repair_check_minutes": "every hour"}})
    assert s["minutes"] == 15.0 and s["check_minutes"] == 30.0
    assert autonomy.settings({"autonomy": {"no_answer_minutes": 0}})["minutes"] == 10.0
    assert autonomy.settings({"autonomy": {"no_answer_minutes": 500}})["minutes"] == 180.0
    assert autonomy.settings({"autonomy": "on"})["when_no_answer"] == "proceed"     # a whole section typed wrong


def test_a_never_list_typed_as_text_protects_those_tools():
    # `jarvis set autonomy.never post_social` stores a plain string; frozenset("post_social") was a set of letters
    s = autonomy.settings({"autonomy": {"never": "post_social, blog_publish"}})
    assert {"post_social", "blog_publish"} <= s["never"] and "p" not in s["never"]
    ok, _ = autonomy.may_proceed(s, "post_social", "Share the post on Facebook and X")
    assert not ok
    assert "run_shell" in s["never"]                                    # the built-in list stays
    assert {"blog_publish"} <= autonomy.settings({"autonomy": {"never": ["blog_publish"]}})["never"]
