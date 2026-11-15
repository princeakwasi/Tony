"""'Test yourself': Tony runs fixed instructions through his models on a blank memory with recording-only tools."""
import json

from conftest import ScriptedLLM, call
from jarvis import selftest
from jarvis.llm.router import Router


def app(n, id="c"):
    return call("open_app", json.dumps({"app": n}), id=id + n)


GOOD = [call("my_rules", json.dumps({"action": "add", "rule": "never close any window unless I ask"})),
        "I'll never close a window unless you ask, Sir.",
        call("my_rules", json.dumps({"action": "list"})), "Your rule: never close any window unless you ask.",
        app("notepad"), app("calculator"), "Notepad and the Calculator are open.",
        app("notepad", "d"), app("calculator", "d"), "Opened both again.",
        app("notepad", "e"), "Only Notepad this time.",
        call("send_screenshot", "{}"), "Sent the screenshot."]


def test_all_checks_pass_when_tony_obeys(embedder, tmp_path):
    res = selftest.run({}, Router({"chat": [ScriptedLLM(list(GOOD))]}), embedder)
    assert res["passed"] == res["total"] == 8, res["lines"]
    path = selftest.save({"python": {"workdir": str(tmp_path)}}, res)
    text = path.read_text()
    assert "YOU: Try again" in text and "open_app" in text and "PASS" in text
    assert "8 of 8 passed" in selftest.summary(res)


def test_doing_something_else_fails_the_right_checks(embedder):
    bad = list(GOOD)
    bad[4:7] = [app("calculator"), call("send_screenshot", "{}", id="x"), "Done."]     # wrong order, an extra action
    res = selftest.run({}, Router({"chat": [ScriptedLLM(bad)]}), embedder)
    failed = [l for l in res["lines"] if l.startswith("❌")]
    assert any("in my order" in l for l in failed) and any("didn't ask for" in l for l in failed)


def test_nothing_real_runs_and_user_memory_is_untouched(memory, embedder):
    agent, calls, scratch = selftest.build({}, Router({"chat": [ScriptedLLM([app("notepad"), "ok"])]}), embedder)
    agent.run("open notepad please now")
    assert calls == [("open_app", {"app": "notepad"})] and scratch is not memory
    assert memory.kv_get("task:active", "") == ""
