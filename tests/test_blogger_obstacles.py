"""The Blogger obstacles Tony listed (and then asked which to tackle first):
1. sharing on Facebook/X failed with "No module named 'playwright'": he now installs a missing part of himself (only
   packages his own setup file lists, one at a time) the moment the browser needs it, and his self-check finds any
   missing part (not only ones a tool error happened to mention);
2. a draft that can't be published as it is: publishing redrafts it itself (tested in test_publish_rewords);
3. empty drafts: they leave the drafts list instead of blocking the queue, and the Blogger clean-up sees every page;
4. Google sign-in: Google's 7-day limit for 'Testing' apps is recognised and its one-time fix named;
5. "let me know which one you'd like me to tackle first": he does them all instead."""
import json
import subprocess
import types
from pathlib import Path

import pytest

from conftest import ScriptedLLM
from jarvis import parts, repair
from jarvis.integrations import browser as br
from jarvis.integrations import google_auth as ga
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, blog
from jarvis.skills.base import SkillError

PYPROJECT = """
[project]
name = "jarvis"
dependencies = [
  "httpx>=0.27",
  "python-docx>=1.1",
  "pillow>=10.0",                # pictures
  "playwright>=1.40",
  "tzdata; sys_platform == 'win32'",
  "never-on-earth; sys_platform == 'nope'",
]

[project.optional-dependencies]
dev = ["pytest>=8.0"]
voice = ["sounddevice>=0.4", "faster-whisper>=1.0"]
"""


@pytest.fixture
def pyproject(tmp_path, monkeypatch):
    p = tmp_path / "pyproject.toml"
    p.write_text(PYPROJECT)
    monkeypatch.setattr(parts, "PYPROJECT", p)
    return p


def ok(code=0, out="", err=""):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


# ---- 1. parts ------------------------------------------------------------------------------------------------------

def test_reads_its_own_parts_list(pyproject, monkeypatch):
    names = [parts.name_of(s) for s in parts.requirements(("voice",))]
    assert names == ["httpx", "python-docx", "pillow", "playwright", "tzdata", "never-on-earth", "sounddevice",
                     "faster-whisper"]
    import builtins
    real = builtins.__import__

    def no_toml(name, *a, **k):                                   # Python 3.10 has no tomllib
        if name == "tomllib":
            raise ImportError
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_toml)
    assert [parts.name_of(s) for s in parts.requirements(("voice",))] == names


def test_only_what_this_computer_needs_and_lacks(pyproject):
    have = {"httpx", "pillow", "python-docx"}
    miss = parts.missing(have=lambda n: n in have)
    assert "playwright>=1.40" in miss and not any(s.startswith("never-on-earth") for s in miss)
    assert any(s.startswith("tzdata") for s in miss) == (__import__("sys").platform == "win32")


def test_a_module_name_maps_to_its_own_package_and_nothing_else(pyproject):
    assert parts.package_for("playwright.sync_api") == "playwright>=1.40"
    assert parts.package_for("docx") == "python-docx>=1.1"
    assert parts.package_for("PIL") == "pillow>=10.0"
    assert parts.package_for("faster_whisper") == "faster-whisper>=1.0"          # an optional voice part
    assert parts.package_for("evil_package") is None                             # never installed blindly
    assert parts.package_for("pytest") is None                                   # dev tools aren't parts


def test_each_part_is_installed_on_its_own(pyproject):
    seen = []

    def runner(cmd, **kw):
        seen.append(cmd[-1])
        return ok() if cmd[-1] != "pillow>=10.0" else ok(1, err="ERROR: No matching distribution found for pillow")
    done, failed = parts.install(["playwright>=1.40", "pillow>=10.0", "httpx>=0.27"], runner=runner)
    assert seen == ["playwright>=1.40", "pillow>=10.0", "httpx>=0.27"]          # one bad one doesn't stop the rest
    assert done == ["playwright>=1.40", "httpx>=0.27"]
    assert failed == {"pillow>=10.0": "ERROR: No matching distribution found for pillow"}


def test_ensure_module_installs_then_imports(pyproject, monkeypatch):
    state = {"there": False}
    real_find = parts.importlib.util.find_spec
    monkeypatch.setattr(parts.importlib.util, "find_spec",
                        lambda n: (object() if state["there"] else None) if n == "playwright" else real_find(n))
    said, cmds = [], []

    def runner(cmd, **kw):
        cmds.append(cmd)
        state["there"] = True
        return ok()
    good, what = parts.ensure_module("playwright", runner=runner, progress=said.append)
    assert good and what == "installed playwright"
    assert cmds[0][-4:] == ["install", "--quiet", "--disable-pip-version-check", "playwright>=1.40"]
    assert said and "playwright" in said[0]
    assert parts.ensure_module("playwright", runner=lambda *a, **k: pytest.fail("already there")) == (True, "")


def test_a_failed_install_is_explained_and_not_hammered(pyproject, monkeypatch):
    monkeypatch.setattr(parts.importlib.util, "find_spec", lambda n: None)
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return ok(1, err="ERROR: Could not find a version that satisfies the requirement greenlet")
    good, what = parts.ensure_module("playwright", runner=runner)
    assert not good and "pip said: ERROR: Could not find a version" in what
    good, what = parts.ensure_module("playwright", runner=runner)
    assert not good and "failed a few minutes ago" in what and len(calls) == 1
    assert parts.ensure_module("totally_unknown")[0] is False


def test_the_browser_installs_playwright_itself_before_starting(monkeypatch):
    import importlib.util
    asked = []
    monkeypatch.setattr(importlib.util, "find_spec", lambda n: None if n == "playwright" else object())
    monkeypatch.setattr(parts, "ensure_module", lambda m, progress=None: asked.append(m) or (True, "installed playwright"))
    assert br.have_playwright(progress=lambda m: None) == ""
    assert asked == ["playwright"]


def test_when_it_cant_be_installed_the_reason_is_said_and_edge_is_fine(monkeypatch):
    import importlib.util
    monkeypatch.setattr(importlib.util, "find_spec", lambda n: None if n == "playwright" else object())
    monkeypatch.setattr(parts, "ensure_module",
                        lambda m, progress=None: (False, "I tried to install playwright and pip said: no internet"))
    b = br.Browser("/tmp/x", True, mode="edge", port=9222)
    with pytest.raises(br.BrowserError) as e:
        b._ensure()
    msg = str(e.value)
    assert "pip said: no internet" in msg and "Edge and its sign-ins are fine" in msg
    assert "Install it with" not in msg and b.started is False             # tried again next time


def test_self_check_finds_a_missing_part_without_any_error(pyproject, monkeypatch):
    app = types.SimpleNamespace(memory=None, cfg={})
    monkeypatch.setattr(parts, "installed", lambda n: n != "playwright")
    found = repair._missing_parts(app)
    assert len(found) == 1 and "playwright" in found[0].what and found[0].safe
    got = []
    monkeypatch.setattr(parts, "install", lambda specs, runner=None: (got.extend(specs) or specs, {}))
    assert found[0].apply() == "installed my missing part(s): playwright"
    assert got == ["playwright>=1.40"]


def test_self_check_reports_what_pip_said(pyproject, monkeypatch):
    app = types.SimpleNamespace(memory=None, cfg={})
    monkeypatch.setattr(parts, "installed", lambda n: n not in ("playwright", "pillow"))
    monkeypatch.setattr(parts, "install", lambda specs, runner=None: (
        ["playwright>=1.40"], {"pillow>=10.0": "ERROR: no wheel for this Python"}))
    out = repair._missing_parts(app)[0].apply()
    assert out.startswith("installed my missing part(s): playwright") and "pillow: ERROR: no wheel" in out
    monkeypatch.setattr(parts, "install", lambda specs, runner=None: ([], {s: "offline" for s in specs}))
    with pytest.raises(RuntimeError, match="pip couldn't install .*playwright: offline"):
        repair._missing_parts(app)[0].apply()


def test_a_part_that_wont_install_here_goes_quiet_unless_a_tool_needs_it(pyproject, monkeypatch, memory):
    app = types.SimpleNamespace(memory=memory, cfg={})
    monkeypatch.setattr(parts, "installed", lambda n: n != "pillow")
    monkeypatch.setattr(parts, "install", lambda specs, runner=None: ([], {s: "ERROR: no wheel" for s in specs}))
    found = repair._missing_parts(app)
    with pytest.raises(RuntimeError):
        found[0].apply()
    assert repair._missing_parts(app) == []                         # not retried (or reported) every half hour
    from jarvis.diagnostics import record_error
    record_error(memory, "make_picture", {}, "No module named 'PIL'")
    assert "pillow" in repair._missing_parts(app)[0].what          # a tool needs it after all: tried again


def test_nothing_missing_nothing_reported(pyproject, monkeypatch):
    monkeypatch.setattr(parts, "installed", lambda n: True)
    assert repair._missing_parts(types.SimpleNamespace(memory=None, cfg={})) == []


def test_a_reused_copy_gets_its_missing_parts_when_moving(tmp_path, monkeypatch):
    """The copy already in the target folder loads Tony's code, but its environment was set up before playwright
    was a part: moving there must fill it in, not just check 'import jarvis'."""
    from jarvis.skills import relocate_skill as rel
    root, t = tmp_path / "old", tmp_path / "Tony"
    for d in (root, t):
        (d / "jarvis").mkdir(parents=True)
        (d / "jarvis" / "__init__.py").write_text("")
        (d / ".git").mkdir()
    py = rel.venv_python(t)
    py.parent.mkdir(parents=True)
    py.write_text("")
    calls = []

    def run(cmd, **kw):
        calls.append([str(c) for c in cmd])
        if "-I" in cmd:
            return ok(0, str(t / "jarvis" / "__init__.py"))
        if cmd[0] == "git" and "rev-parse" in cmd:
            return ok(0, "abc")
        return ok()
    done = rel.build(root, t, "main", run=run)
    assert [str(py), "-m", "pip", "install", "--quiet", "-e", str(t)] in calls
    assert "checked its Python environment has all my parts" in done


# ---- 3. empty drafts ---------------------------------------------------------------------------------------------

@pytest.fixture
def bctx(memory, tmp_path):
    return SkillContext(memory=memory, config={"python": {"workdir": str(tmp_path)}, "blog": {"blogger_blog_id": "9"}})


def test_an_empty_draft_no_longer_blocks_the_queue(bctx, monkeypatch):
    pd = personal(bctx.memory)
    good = pd.add_blog_draft(topic="t", title="Ghana's cocoa harvest", html="<p>Real text here.</p>", labels="[]",
                             social="", warnings="")
    empty = pd.add_blog_draft(topic="t", title="", html="<p> &nbsp;</p>", labels="[]", social="", warnings="")
    saved = []
    monkeypatch.setattr(blog, "next_save_in", lambda ctx: 0)
    monkeypatch.setattr(blog, "save_blogger_draft", lambda ctx, title, html, labels: saved.append(title) or
                        {"id": "r1", "via": "api"})
    r = blog.sync_next_draft(bctx)                       # the empty one was newest: it used to be tried every time
    assert saved == ["Ghana's cocoa harvest"] and r["id"] == good
    assert pd.get_blog_post(empty)["status"] == "discarded"
    assert empty not in [p["id"] for p in pd.blog_posts("draft", limit=50)]
    assert "had no text" in pd.get_blog_post(empty)["warnings"]


def test_publishing_an_empty_draft_says_so(bctx, monkeypatch):
    pid = personal(bctx.memory).add_blog_draft(topic="t", title="Untitled", html="", labels="[]", social="", warnings="")
    monkeypatch.setattr(blog, "blogger_request", lambda *a, **k: pytest.fail("nothing to send to Blogger"))
    with pytest.raises(SkillError, match="has no text, so there's nothing to publish"):
        blog.BlogPublish(bctx).run(draft_id=pid)
    assert personal(bctx.memory).get_blog_post(pid)["status"] == "discarded"


def test_blogger_clean_up_reads_every_page_and_tonys_discarded_ones(bctx, monkeypatch):
    pd = personal(bctx.memory)
    gone = pd.add_blog_draft(topic="t", title="", html="", labels="[]", social="", warnings="")
    pd.update_blog_post(gone, remote_id="e2", status="discarded")
    kept = pd.add_blog_draft(topic="t", title="Mine", html="<p>text</p>", labels="[]", social="", warnings="")
    pd.update_blog_post(kept, remote_id="e3")
    old = "2026-01-01T00:00:00Z"
    pages = {None: {"items": [{"id": "e1", "title": "", "content": "", "updated": old}], "nextPageToken": "p2"},
             "p2": {"items": [{"id": "e2", "title": "(untitled)", "content": "<br>", "updated": old},
                              {"id": "e3", "title": "", "content": "", "updated": old}]}}
    calls = []

    def req(ctx, method, path, params=None, **kw):
        calls.append((method, path, (params or {}).get("pageToken")))
        return pages[(params or {}).get("pageToken")] if method == "GET" else {}
    monkeypatch.setattr(blog, "blogger_request", req)
    found = repair._empty_drafts(types.SimpleNamespace(), bctx)
    assert len(found) == 1 and "2 empty" in found[0].what            # e1 (page 1) and e2 (page 2); e3 is Tony's
    found[0].apply()
    assert [c[1] for c in calls if c[0] == "DELETE"] == ["/posts/e1", "/posts/e2"]


# ---- 4. Google sign-in ---------------------------------------------------------------------------------------------

@pytest.fixture
def auth(tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s", "project_id": "tony-123"}}))
    return ga.GoogleAuth(str(secret), str(tmp_path / "token.json"))


def test_a_sign_in_ending_after_a_week_names_the_lasting_fix(auth):
    now = 1_800_000_000.0
    words = auth.expired_words(400, '{"error": "invalid_grant", "error_description": "Token has been expired or '
                                     'revoked."}', {"created": now - 7 * 86400 - 3600}, now=now)
    assert "a week after you signed in" in words and "'Testing'" in words
    assert "https://console.cloud.google.com/apis/credentials/consent?project=tony-123" in words
    assert "Publish app" in words and "connect my Google account" in words
    assert "separate from the sign-ins in my Edge window" in words


def test_an_old_token_with_no_date_still_gets_the_hint(auth):
    words = auth.expired_words(400, '{"error": "invalid_grant"}', {})
    assert "if this keeps happening about once a week" in words.lower() and "Publish app" in words


def test_a_one_day_old_revoked_sign_in_is_just_reconnected(auth):
    now = 1_800_000_000.0
    words = auth.expired_words(400, '{"error": "invalid_grant"}', {"created": now - 86400}, now=now)
    assert "Publish app" not in words and "connect my Google account" in words


def test_new_sign_ins_remember_when_they_happened(auth):
    http = types.SimpleNamespace(post=lambda *a, **k: types.SimpleNamespace(
        status_code=200, json=lambda: {"refresh_token": "r", "access_token": "a", "expires_in": 3600}))
    tok = auth._exchange("code", "http://127.0.0.1:1", "v", http=http)
    assert tok["created"] > 0 and json.loads(auth.token_path.read_text())["created"] == tok["created"]


def test_self_check_tells_the_weekly_fix(auth, monkeypatch):
    auth.token_path.write_text(json.dumps({"refresh_token": "r", "created": 0}))
    msg = auth.expired_words(400, '{"error": "invalid_grant"}', {})
    monkeypatch.setattr(ga, "from_config", lambda cfg: types.SimpleNamespace(
        headers=lambda: (_ for _ in ()).throw(ga.GoogleAuthError(msg))))
    app = types.SimpleNamespace(cfg={"google": {"token": str(auth.token_path)}})
    p = repair._google(app, SkillContext(memory=None, config={}))[0]
    assert "every 7 days" in p.what and "click 'Publish app' once" in p.you


# ---- 5. "which one should I tackle first?" ---------------------------------------------------------------------------

def test_asking_which_first_makes_him_do_them_all(memory, embedder):
    from jarvis.agent import Agent
    from jarvis.agent.loop import asks_which_first
    from jarvis.llm.router import Router
    from jarvis.skills import SkillRegistry
    handed_back = ("Sir, the Blogger-related hiccups are: 1. Draft #472 didn't publish. 2. Sharing keeps failing. "
                   "Those are the current Blogger obstacles. Let me know which one you'd like me to tackle first.")
    assert asks_which_first(handed_back)
    llm = ScriptedLLM([handed_back, "Done: fixed both; details below."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 10)]})
    reg = SkillRegistry.discover(SkillContext(memory=memory), embedder)
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=4)
    out = agent.run("what's wrong with my blog posting?")
    assert out == "Done: fixed both; details below."
    second = llm.calls[1]
    note = second["messages"][-1]["content"]
    assert "don't make the user choose which one to do first" in note and "fix_problems" in note
    offered = {t["function"]["name"] if "function" in t else t.get("name") for t in second["tools"] or []}
    assert {"fix_problems", "blog_publish"} <= offered
    agent.wait_background(5)


@pytest.mark.parametrize("text", ["Here is the first draft.", "Let me know which day works for you to meet first",
                                  "Which design would you like? The first is darker.",
                                  "Tell me which file you want me to open."])
def test_ordinary_questions_are_not_mistaken_for_it(text):
    from jarvis.agent.loop import asks_which_first
    assert not asks_which_first(text)
