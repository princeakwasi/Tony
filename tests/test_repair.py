"""Tony fixes his own problems with approval, verifies each fix, and reports back (instead of only telling the user)."""
import json
import time
from types import SimpleNamespace

import pytest

from conftest import ScriptedLLM, call
from jarvis import repair, selfcheck
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.repair import Problem
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.repair_skill import FixProblems


def problem(pid="updates.local_edits", area="Updates", fixes=True, works=True, state=None):
    state = state if state is not None else {"broken": True, "applied": 0}

    def apply():
        state["applied"] += 1
        if works:
            state["broken"] = False
        return "put 2 hand-edited files safely aside"
    return Problem(pid, area, "2 of my files were edited, so I can't update myself",
                   fix="put those edits safely aside" if fixes else "", you="" if fixes else "paste a new key to me",
                   apply=apply if fixes else None, still=(lambda: state["broken"]) if fixes else None), state


def test_fix_then_verify_then_report():
    p, st = problem()
    out = repair.report(repair.fix([p]), [p])
    assert st["applied"] == 1 and "I fixed 1 of 1" in out and "✅ Updates: put 2 hand-edited files safely aside." in out


def test_a_fix_that_changed_nothing_is_not_called_fixed():
    p, st = problem(works=False)
    out = repair.report(repair.fix([p]))
    assert "I fixed 0 of 1" in out and "⚠️ Updates" in out and "isn't solved yet" in out


def test_a_fix_that_fails_is_reported_with_the_reason():
    p = Problem("x.y", "Blog", "drafts stuck", fix="send them", apply=lambda: (_ for _ in ()).throw(RuntimeError("Blogger said no")),
                still=lambda: True)
    assert "❌ Blog: I couldn't fix it: Blogger said no." in repair.report(repair.fix([p]))


def test_what_only_the_user_can_do_is_said_plainly():
    mine, _ = problem()
    yours, _ = problem("models.none", "AI models", fixes=False)
    text = repair.describe([mine, yours])
    assert "I can fix 1 myself" in text and "Only you can fix:" in text and "Paste a new key to me." in text
    assert repair.select([mine, yours], "") == [mine] and repair.select([mine, yours], "the updates one") == [mine]
    assert repair.select([mine, yours], "blog") == []


# ---- the morning job: ask, then fix, then report ----------------------------------------------------------------

def test_offer_fixes_only_after_yes_and_reports_back():
    p, st = problem()
    said, asked = [], []
    assert repair.offer(None, said.append, ask=lambda t: asked.append(t) or True, problems=[p]) == "fixed"
    assert "Shall I fix it now?" in asked[0] and "I can fix 1 myself" in asked[0]
    assert st["applied"] == 1 and "I fixed 1 of 1" in said[0]


def test_offer_declined_changes_nothing():
    p, st = problem()
    said = []
    assert repair.offer(None, said.append, ask=lambda t: False, problems=[p]) == "declined"
    assert st["applied"] == 0 and "left them as they are" in said[0]


def test_offer_without_a_way_to_ask_tells_how():
    p, st = problem()
    said = []
    assert repair.offer(None, said.append, ask=lambda t: None, problems=[p]) == "told"
    assert st["applied"] == 0 and "Say “fix them”" in said[0]


def test_morning_self_check_offers_the_fix_instead_of_only_telling(monkeypatch):
    p, st = problem()
    monkeypatch.setattr(selfcheck, "run_checks", lambda app: [("WARN", "Updates", "edited"), ("WARN", "AI models", "allowance used up")])
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [p])
    monkeypatch.setattr(repair, "ask_on_telegram", lambda t: True)
    offered = []
    monkeypatch.setattr(repair, "offer", lambda app, say, problems=None, **k: offered.append(problems) or "fixed")
    said = []
    selfcheck.daily(SimpleNamespace(cfg={}), said.append)
    for _ in range(50):
        if offered:
            break
        time.sleep(0.02)
    assert offered == [[p]] and len(said) == 1 and "allowance used up" in said[0] and "Updates" not in said[0]


# ---- real detectors ---------------------------------------------------------------------------------------------

def test_low_disk_only_deletes_tonys_own_old_files(tmp_path):
    shots = tmp_path / "screenshots"
    shots.mkdir()
    old, new, mine = shots / "old.png", shots / "new.png", tmp_path / "my-thesis.docx"
    for f in (old, new, mine):
        f.write_bytes(b"x" * 1000)
    import os
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    app = SimpleNamespace(cfg={"python": {"workdir": str(tmp_path)}})
    free = [2.0]
    [p] = repair._disk(app, free_gb=lambda: free[0])
    assert "none of your files" in p.fix
    free[0] = 9.0
    res = repair.fix([p])
    assert res[0]["ok"] and not old.exists() and new.exists() and mine.exists()


def test_a_switched_off_model_is_tested_and_switched_back_on():
    class B:
        label = "groq/gpt"
        def __init__(self): self.ok = True
        def chat(self, messages, **k):
            if not self.ok:
                raise RuntimeError("401 invalid api key")
    b, st = B(), SimpleNamespace(reason="disabled: 401", cooldown_until=9e9, last_error="x")
    app = SimpleNamespace(router=SimpleNamespace(chains={"chat": [b]}, state={"groq/gpt": st}))
    [p] = repair._models(app)
    assert repair.fix([p])[0]["ok"] and st.reason == ""
    st.reason, b.ok = "disabled: 401", False
    [p] = repair._models(app)
    r = repair.fix([p])[0]
    assert not r["ok"] and "paste a new groq key" in r["why"]


def test_error_hint_only_for_repairable_kinds():
    assert "fix_problems" in repair.hint("ERROR: the browser connection broke (Target closed)")
    assert "fix_problems" in repair.hint("ERROR: No module named 'docx'")
    assert repair.hint("ERROR: no file named cv.pdf") == ""


# ---- the tool, and the approval ---------------------------------------------------------------------------------

@pytest.fixture
def skill(memory, monkeypatch):
    p, st = problem()
    other, _ = problem("models.none", "AI models", fixes=False)
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [p, other])
    FixProblems._cache = (0.0, [])
    ctx = SkillContext(config={}, memory=memory)
    ctx.app = SimpleNamespace(cfg={})
    return FixProblems(ctx), st


def test_find_is_free_fix_asks_with_the_exact_plan(skill):
    sk, st = skill
    assert not sk.is_risky({"action": "find"}) and sk.is_risky({"action": "fix"})
    assert "1. Updates: put those edits safely aside" in sk.describe_call({"action": "fix"})
    assert "I can fix 1 myself" in sk.run() and st["applied"] == 0


def test_fix_reports_what_was_fixed_and_what_needs_the_user(skill):
    sk, st = skill
    out = sk.run(action="fix")
    assert st["applied"] == 1 and "I fixed 1 of 1" in out and "Still needs you:" in out and "AI models" in out


def test_tony_repairs_after_a_tool_error_instead_of_only_reporting(memory, embedder, monkeypatch):
    p, st = problem("browser.edge_closed", "Browser")
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [p])
    FixProblems._cache = (0.0, [])
    llm = ScriptedLLM([call("browse_web", json.dumps({"url": "https://example.com"})),
                       call("fix_problems", json.dumps({"action": "fix"}), id="c2"),
                       "My Edge window had closed; I reopened it and it's fixed, Sir."])
    router = Router({"chat": [llm]})
    ctx = SkillContext(config={}, memory=memory, router=router)
    ctx.app = SimpleNamespace(cfg={})
    reg = SkillRegistry.discover(ctx, embedder)

    def broken(**k):
        from jarvis.skills.base import SkillError
        raise SkillError("the browser connection broke (Target closed)")
    reg.skills["browse_web"].run = broken
    asked = []
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1}}, router, reg, memory,
                              lambda d: asked.append(d) or True, learn=False)
    out = agent.run("open example.com in the browser")
    tool_msgs = [m["content"] for m in llm.calls[1]["messages"] if m.get("role") == "tool"]
    assert "call fix_problems" in tool_msgs[0]                                  # told he can repair it himself
    assert "fix_problems" in {t["function"]["name"] for t in llm.calls[1]["tools"]}
    assert asked and "fix these problems" in asked[0] and st["applied"] == 1 and "fixed" in out
