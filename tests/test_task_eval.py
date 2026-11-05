import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
import run_tasks  # noqa: E402

from conftest import ScriptedLLM, call  # noqa: E402
from jarvis.agent import Agent  # noqa: E402
from jarvis.app import App  # noqa: E402
from jarvis.llm.router import Router  # noqa: E402
from jarvis.skills import SkillContext, SkillRegistry  # noqa: E402


def make_app(memory, embedder, replies):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
    cfg: dict = {}  # one shared dict: skills read ctx.config, run_task mutates app.cfg (same object, as in build_app)
    ctx = SkillContext(config=cfg, memory=memory, router=router)
    reg = SkillRegistry.discover(ctx, embedder)
    ctx.registry = reg
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=40, learn=False)
    return App(cfg, router, embedder, memory, reg, agent)


def test_harness_passes_a_genuinely_completed_task(memory, embedder, tmp_path):
    app = make_app(memory, embedder, [call("calculator", '{"expression": "0.175*2340"}'), "That's 409.5 exactly."])
    task = {"name": "pct", "prompt": "17.5% of 2340?", "checks": ["used('calculator')", "said('409.5')"]}
    r = run_tasks.run_task(app, task, tmp_path)
    assert r.passed and r.failed == [] and r.tools == ["calculator"]


def test_harness_fails_when_effect_missing(memory, embedder, tmp_path):
    # model answers without calling the tool -> the state check must fail
    app = make_app(memory, embedder, ["Sure, 409.5."])
    task = {"name": "pct", "prompt": "17.5% of 2340?", "checks": ["used('calculator')", "said('409.5')"]}
    r = run_tasks.run_task(app, task, tmp_path)
    assert not r.passed and "used('calculator')" in r.failed


def test_harness_checks_real_state_not_just_the_answer(memory, embedder, tmp_path):
    app = make_app(memory, embedder, [call("add_task", json.dumps({"title": "submit visa", "priority": "high", "due": "friday"})),
                                      "Added your visa task."])
    task = {"name": "visa", "prompt": "add a high priority task to submit my visa by friday",
            "checks": ["used('add_task')", "any('visa' in t for t in task_titles())",
                       "any(t['priority']=='high' and t['due'] for t in open_tasks())"]}
    r = run_tasks.run_task(app, task, tmp_path)
    assert r.passed, r.failed


def test_setup_runs_before_the_prompt(memory, embedder, tmp_path):
    app = make_app(memory, embedder, [call("complete_task", '{"task_id": 1}'), "Done."])
    task = {"name": "complete", "setup": ["from jarvis.memory.personal import personal; personal(app.memory).add_task('buy groceries')"],
            "prompt": "mark the groceries task done",
            "checks": ["all(t['done'] for t in all_tasks() if 'groceries' in t['title'].lower())"]}
    r = run_tasks.run_task(app, task, tmp_path)
    assert r.passed, r.failed


def test_file_effect_check(memory, embedder, tmp_path):
    app = make_app(memory, embedder, [call("write_file", json.dumps({"path": "shopping.txt", "content": "eggs, milk, bread"})), "Saved."])
    task = {"name": "file", "prompt": "write shopping.txt with eggs milk bread",
            "checks": ["used('write_file')", "ws_has('eggs')"]}
    r = run_tasks.run_task(app, task, tmp_path)
    assert r.passed, r.failed
    assert (tmp_path / "shopping.txt").exists()  # written into the eval sandbox, not the real home dir


def test_bad_check_expression_is_reported_not_crashed(memory, embedder, tmp_path):
    app = make_app(memory, embedder, ["hi"])
    task = {"name": "oops", "prompt": "hi", "checks": ["this_helper_does_not_exist()"]}
    r = run_tasks.run_task(app, task, tmp_path)
    assert not r.passed and "raised" in r.failed[0]


def test_shipped_tasks_yaml_is_well_formed():
    import yaml
    tasks = yaml.safe_load(open(Path(run_tasks.__file__).with_name("tasks.yaml")))
    assert len(tasks) >= 12
    for t in tasks:
        assert t.get("prompt") and t.get("checks") and isinstance(t["checks"], list)
        for expr in t["checks"]:
            compile(expr, "<check>", "eval")  # every check is a valid expression
