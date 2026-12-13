"""Tony builds websites, programs and tools himself: he writes the code, really runs and tests it, and repairs what
fails. Only the AI's answers are scripted here; the checks run for real."""
import json
import threading

import pytest

from jarvis import builder as b

DESC = "A tip calculator that splits a restaurant bill between friends and shows each share"


class Model:
    chains = {"writer": [1]}

    def __init__(self, answers):
        self.answers, self.prompts = list(answers), []

    def chat(self, role, messages, **kw):
        self.prompts.append(messages[0]["content"])
        a = self.answers.pop(0)
        return type("R", (), {"content": a if isinstance(a, str) else json.dumps(a)})()


def site(js="function share(total, n) { return total / n; }\n", html_extra=""):
    return {"kind": "website", "entry": "index.html", "requirements": [], "files": {
        "index.html": f"<!doctype html><html><head><link rel='stylesheet' href='style.css'></head><body><h1>Tips</h1>"
                      f"<script src='app.js'></script>{html_extra}</body></html>",
        "style.css": "body { font-family: sans-serif; }\n", "app.js": js, "README.md": "Tip calculator\n"}}


def program(logic="def share(total, people):\n    return round(total / people, 2)\n", main_extra=""):
    return {"kind": "python", "entry": "main.py", "requirements": [], "files": {
        "calc.py": logic,
        "main.py": "from calc import share\n\n" + main_extra + "\nif __name__ == '__main__':\n    print(share(100, 4))\n",
        "tests/test_calc.py": "from calc import share\n\n\ndef test_share():\n    assert share(100, 4) == 25\n",
        "README.md": "Tip calculator\n"}}


SERVER = """import os
from http.server import BaseHTTPRequestHandler, HTTPServer


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response({status})
        self.end_headers()
        self.wfile.write(b"<h1>Tips</h1>")


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(os.environ.get("PORT", "5000"))), H).serve_forever()
"""


def webapp(status=200):
    return {"kind": "webapp", "entry": "app.py", "requirements": [],
            "files": {"app.py": SERVER.replace("{status}", str(status)), "README.md": "x\n"}}


@pytest.fixture
def cfg(tmp_path):
    return {"builder": {"projects_dir": str(tmp_path / "projects")}}


def build(cfg, answers, **kw):
    said = []
    model = Model(answers)
    res = b.build_project(kw.pop("name", "Tip Calc"), kw.pop("description", DESC), model, cfg, say=said.append, **kw)
    return res, model, said


# ---- websites ------------------------------------------------------------------------------------------------------

def test_a_working_website_is_built_and_says_how_to_open_it(cfg, tmp_path):
    res, model, said = build(cfg, [site()])
    assert res["ok"] and res["kind"] == "website" and res["rounds"] == 0
    assert (tmp_path / "projects" / "Tip-Calc" / "index.html").is_file()
    assert "index.html" in res["start"] and "every file the pages use is there" in res["checked"]
    msg = b.result_message("Tip Calc", res)
    assert "built and working" in msg and "Claude" not in msg


def test_a_page_pointing_at_a_missing_file_is_caught_and_repaired(cfg):
    broken = site()
    del broken["files"]["app.js"]
    res, model, _ = build(cfg, [broken, site()])
    assert res["ok"] and res["rounds"] == 1
    assert "refers to 'app.js', but that file isn't in the project" in model.prompts[1]


def test_javascript_syntax_errors_are_caught(cfg):
    import shutil
    if not shutil.which("node"):
        pytest.skip("node not installed")
    res, model, _ = build(cfg, [site(js="function share(total, n) { return total / ; }\n"), site()])
    assert res["ok"] and res["rounds"] == 1 and "JavaScript syntax error" in model.prompts[1]


def test_scripts_from_the_internet_are_refused_but_links_are_fine(cfg):
    cdn = site(html_extra="<script src='https://cdn.example.com/lib.js'></script><a href='https://example.com'>x</a>")
    res, model, _ = build(cfg, [cdn, site()])
    assert res["ok"] and "from the internet" in model.prompts[1] and "https://example.com'" not in model.prompts[1].split("Problems")[1].split("Fix the real")[0].replace("cdn.example.com", "")


# ---- programs --------------------------------------------------------------------------------------------------------

def test_a_program_is_compiled_tested_and_started(cfg, tmp_path):
    res, _, said = build(cfg, [program()])
    assert res["ok"] and res["kind"] == "python"
    assert res["checked"] == ["the code is valid Python", "its tests pass", "it starts without crashing"]
    assert "double-click" in res["start"]


def test_a_failing_test_goes_back_to_the_model_with_the_output(cfg):
    wrong = program(logic="def share(total, people):\n    return total * people\n")
    res, model, _ = build(cfg, [wrong, program()])
    assert res["ok"] and res["rounds"] == 1
    assert "the tests fail" in model.prompts[1] and "assert" in model.prompts[1] and "calc.py" in model.prompts[1]


def test_a_syntax_error_and_a_crash_on_start_are_caught(cfg):
    bad_syntax = program(logic="def share(total, people)\n    return 1\n")
    crash = program(main_extra="raise RuntimeError('boom at import')\n")
    res, model, _ = build(cfg, [bad_syntax, crash, program()])
    assert res["ok"] and res["rounds"] == 2
    assert "syntax error" in model.prompts[1] and "crashes when started" in model.prompts[2]


def test_a_program_that_waits_for_typing_is_not_a_crash(cfg):
    asks = program()
    asks["files"]["main.py"] = "name = input('Your name: ')\nprint(name)\n"
    res, _, _ = build(cfg, [asks])
    assert res["ok"]


def test_it_gives_up_honestly_with_the_real_problem(cfg):
    wrong = program(logic="def share(total, people):\n    return 0\n")
    res, _, _ = build(cfg, [wrong] * (b.MAX_FIXES + 1))
    assert not res["ok"] and "the tests fail" in res["note"]
    msg = b.result_message("Tip Calc", res)
    assert "build Tip Calc again" in msg and "Claude" not in msg


# ---- web apps --------------------------------------------------------------------------------------------------------

def test_a_server_is_started_and_its_page_fetched(cfg):
    res, _, _ = build(cfg, [webapp()])
    assert res["ok"] and "the server starts and its pages load" in res["checked"]


def test_a_server_answering_with_an_error_is_caught(cfg):
    res, model, _ = build(cfg, [webapp(500), webapp()])
    assert res["ok"] and res["rounds"] == 1 and "answers with an error (500)" in model.prompts[1]


# ---- changing and continuing -----------------------------------------------------------------------------------------

def test_change_an_existing_project(cfg, tmp_path):
    build(cfg, [site()])
    changed = site(js="function share(total, n) { return (total * 1.1) / n; }\n")
    html = changed["files"]["index.html"].replace("<link rel='stylesheet' href='style.css'>", "")
    # only the changed files come back (plain-text blocks), and a removed file says so
    answer = ("KIND: website\nENTRY: index.html\nREQUIREMENTS: none\n"
              f"=== FILE: app.js ===\n{changed['files']['app.js']}=== END FILE ===\n"
              f"=== FILE: index.html ===\n{html}\n=== END FILE ===\n=== DELETE FILE: style.css ===\n")
    res, model, said = build(cfg, [answer], description="", change="add a 10% service charge")
    assert res["ok"] and "add a 10% service charge" in model.prompts[0] and "=== FILE: app.js ===" in model.prompts[0]
    root = tmp_path / "projects" / "Tip-Calc"
    assert "1.1" in (root / "app.js").read_text() and not (root / "style.css").exists()      # stale file removed


def test_build_again_carries_on_without_rewriting(cfg):
    build(cfg, [site()])
    res, model, said = build(cfg, [], description="")
    assert res["ok"] and not model.prompts and any("Carrying on" in s for s in said)


# ---- safety of what the model may write ---------------------------------------------------------------------------------

def test_only_safe_text_files_inside_the_project_are_accepted():
    p = b.parse_project(json.dumps({"kind": "python", "entry": "main.py", "requirements": ["flask", "rm -rf /", "os"],
                                    "files": {"main.py": "print(1)", "../evil.py": "x", ".env": "SECRET=1",
                                              "run.bat": "format c:", "/abs.py": "print(2)"}}))
    assert set(p["files"]) == {"main.py", "abs.py"} and p["requirements"] == ["flask"]
    assert b.parse_project("not json") is None
    assert b.parse_project(json.dumps({"files": {"a.exe": "x"}})) is None


# ---- the tool ----------------------------------------------------------------------------------------------------------

def test_tool_starts_the_build_and_reports_when_done(cfg, monkeypatch):
    from jarvis.skills.base import SkillContext
    from jarvis.skills.dev import BuildProject
    monkeypatch.setattr(b, "JOBS", {})
    said, done = [], threading.Event()
    ctx = SkillContext(config=cfg, memory=None, router=Model([site()]))
    ctx.app = type("A", (), {"runtime": type("R", (), {"say": lambda self, m, **k: (said.append(m), done.set())})()})()
    out = BuildProject(ctx).run(name="Tip Calc", description=DESC)
    assert "Started building" in out and done.wait(20)
    assert "built and working" in said[0]


def test_tool_needs_a_real_description_for_something_new(cfg):
    from jarvis.skills.base import SkillContext, SkillError
    from jarvis.skills.dev import BuildProject
    with pytest.raises(SkillError, match="too short"):
        BuildProject(SkillContext(config=cfg, memory=None, router=None)).run(name="Thing", description="a site")


@pytest.mark.parametrize("q", ["build me a website for my church", "make a budget tracker program",
                               "create a snake game", "add a dark mode to my website"])
def test_requests_to_build_reach_the_builder_not_claude_code(memory, embedder, cfg, q):
    from jarvis.skills import SkillContext, SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory, router=None), embedder)
    names = [s.name for s in reg.select(q, 8)]
    assert "build_project" in names and "draft_claude_code_prompt" not in names and "write_app_project" not in names
