"""Corrections stick (lessons), updates wait for passing tests, and Tony tests himself after updating."""
import json
import subprocess
import time
from types import SimpleNamespace

from conftest import ScriptedLLM, call
from jarvis import lessons, selftest, updater
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.rules_skill import MyLessons


# ---- lessons from corrections ------------------------------------------------------------------------------------

def _agent(memory, embedder, chat):
    llm = ScriptedLLM(list(chat))
    router = Router({"chat": [llm]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    opened = []
    reg.skills["open_app"].run = lambda **k: opened.append(k.get("app")) or f"Opened {k.get('app')}."
    agent = Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1}}, router, reg, memory,
                              lambda d: True, learn=False)
    return agent, llm, opened


def test_a_correction_becomes_a_lesson_used_on_the_next_similar_request(memory, embedder):
    agent, llm, opened = _agent(memory, embedder, [
        call("open_app", '{"app": "wordpad"}'), "Opened WordPad.",
        call("open_app", '{"app": "notepad"}', id="c2"), "Opened Notepad.",
        call("open_app", '{"app": "notepad"}', id="c3"), "Opened Notepad."])
    agent.run("open my writing app on the laptop")
    out = agent.run("That isn't what I wanted. My writing app is Notepad, not WordPad")
    assert "Noted: when you say “my writing app”, you mean Notepad." in out    # the phrase, and the lesson below
    [row] = lessons.load(memory)
    assert row["asked"] == "open my writing app on the laptop" and "Notepad" in row["correction"]
    assert row["tools"] == ["open_app"]
    agent.run("please open my writing app")                       # days later, worded a little differently
    system = llm.calls[4]["messages"][0]["content"]
    assert "LESSONS from requests like this one" in system and "My writing app is Notepad" in system


def test_an_empty_complaint_or_an_unrelated_request_teaches_nothing(memory):
    assert lessons.add(memory, "open my writing app", "That isn't what I wanted", ["open_app"]) is None
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Notepad", ["open_app"])
    assert lessons.relevant(memory, "what is the weather in Accra today") == []
    assert lessons.relevant(memory, "open the writing app")[0]["id"] == 1


def test_a_newer_correction_replaces_the_older_and_lessons_can_be_forgotten(memory):
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Notepad", ["open_app"])
    lessons.add(memory, "open my writing app on the laptop", "my writing app is Microsoft Word now", ["open_app"])
    assert [r["correction"] for r in lessons.load(memory)] == ["my writing app is Microsoft Word now"]
    sk = MyLessons(SkillContext(config={}, memory=memory))
    assert "Microsoft Word" in sk.run()
    assert "Forgotten 1" in sk.run(action="forget", which="2") and lessons.load(memory) == []


def test_a_correction_whose_retry_was_judged_wrong_is_not_learned(memory, embedder):
    agent, llm, _ = _agent(memory, embedder, [call("open_app", '{"app": "wordpad"}'), "Opened WordPad.",
                                              "I can't find that app, Sir.", "I tried, but no such app is here.",
                                              "I tried, but no such app is here."])
    agent.run("open my writing app on the laptop")
    agent.run("That isn't what I wanted. My writing app is Notepad, not WordPad")
    assert lessons.load(memory) == []                              # nothing worked the second time: nothing to keep


# ---- updates wait for the automatic tests -------------------------------------------------------------------------

def _repo(tmp_path, with_workflow=True):
    def g(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    g("config", "user.email", "t@t"), g("config", "user.name", "t")
    g("remote", "add", "origin", "https://github.com/someone/tony.git")
    if with_workflow:
        (tmp_path / ".github" / "workflows").mkdir(parents=True)
        (tmp_path / ".github" / "workflows" / "tests.yml").write_text("name: tests\n")
    (tmp_path / "a.txt").write_text("x")
    g("add", "-A"), g("commit", "-q", "-m", "one")
    return updater.head(tmp_path)


def test_test_results_are_read_from_github(tmp_path):
    sha = _repo(tmp_path)
    assert updater.repo_slug(tmp_path) == "someone/tony"
    runs = lambda *r: (lambda url: {"check_runs": list(r)})
    done = lambda c: {"status": "completed", "conclusion": c}
    assert updater.tests_state(tmp_path, sha, fetch=runs(done("success"))) == "passed"
    assert updater.tests_state(tmp_path, sha, fetch=runs(done("success"), done("failure"))) == "failed"
    assert updater.tests_state(tmp_path, sha, fetch=runs({"status": "in_progress"})) == "running"
    assert updater.tests_state(tmp_path, sha, fetch=runs()) == "running"                     # just pushed
    assert updater.tests_state(tmp_path, sha, fetch=runs(), now=time.time() + 3600) == "unknown"   # tests never ran
    assert updater.tests_state(tmp_path, sha, fetch=runs({"status": "in_progress"}), now=time.time() + 3600) == "unknown"

    def down(url):
        raise OSError("no internet")
    assert updater.tests_state(tmp_path, sha, fetch=down) == "unknown"                       # never blocks an update


def test_no_test_file_means_nothing_to_wait_for(tmp_path):
    sha = _repo(tmp_path, with_workflow=False)
    assert updater.tests_state(tmp_path, sha, fetch=lambda u: {"check_runs": [{"status": "completed",
                                                                               "conclusion": "failure"}]}) == "unknown"


def test_a_version_that_failed_its_tests_is_not_installed(tmp_path, monkeypatch):
    sha = _repo(tmp_path)
    calls = []

    def fake_git(root, *a, **k):
        calls.append(a)
        if a[0] == "fetch":
            return 0, ""
        if a[:2] == ("rev-parse", "FETCH_HEAD"):
            return 0, "b" * 40
        if a[0] == "merge-base":
            return 0, ""
        if a[0] == "log":
            return 0, "A broken change"
        return 0, ""
    monkeypatch.setattr(updater, "git", fake_git)
    monkeypatch.setattr(updater, "head", lambda root: sha)
    monkeypatch.setattr(updater, "tests_state", lambda root, s, **k: "failed")
    res = updater.check_and_apply(tmp_path, "main")
    assert not res["updated"] and "FAILED its automatic tests" in res["reason"]
    assert not any(a[0] == "merge" for a in calls)                 # the working version stays
    monkeypatch.setattr(updater, "tests_state", lambda root, s, **k: "running")
    assert "still running" in updater.check_and_apply(tmp_path, "main")["reason"]


# ---- Tony tests himself after an update --------------------------------------------------------------------------

def test_after_update_reports_and_flags_what_got_worse(memory, embedder, tmp_path, monkeypatch):
    results = [{"passed": 2, "total": 2, "lines": ["✅ Saves a rule", "✅ Does both steps"], "detail": "d"},
               {"passed": 1, "total": 2, "lines": ["✅ Saves a rule", "❌ Does both steps — apps opened: none"],
                "detail": "d"}]
    monkeypatch.setattr(selftest, "run", lambda cfg, router, embedder, say=None: results.pop(0))
    app = SimpleNamespace(cfg={"python": {"workdir": str(tmp_path)}}, memory=memory,
                          router=SimpleNamespace(chains={"chat": [object()]}))
    said, files = [], []
    selftest.after_update(app, said.append, lambda p, c: files.append(p), embedder)
    assert "2 of 2 passed" in said[0] and "fail now" not in said[0] and len(files) == 1
    selftest.after_update(app, said.append, lambda p, c: files.append(p), embedder)
    assert "passed before this update and fail now: Does both steps" in said[1]


def test_after_update_can_be_switched_off(memory, embedder):
    app = SimpleNamespace(cfg={"selftest": {"after_update": False}}, memory=memory,
                          router=SimpleNamespace(chains={"chat": [object()]}))
    assert selftest.after_update(app, lambda m: 1 / 0) is None
