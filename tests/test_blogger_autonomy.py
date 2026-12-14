"""Tony asked for more Blogger autonomy. What was missing (the rest already existed):
- a Blogger call that fails on the way (network blip, 429/5xx) is tried once more; a 401 on a token that looked fresh
  gets a renewed token once; a POST is never repeated (it could make a second copy of a post)
- exact duplicate drafts are deleted by Tony himself, like empty ones, keeping one copy and every copy his records use;
  each deletion is written to draft_cleaner.log
- blog_stats can save its report (time, numbers, errors) to Documents/Tony Reports/blogger_report.txt
- self-written skills that were disabled for using self.run_tool / self.config (which skills now have) are put back
  at the next start, once; ones that would still crash are reported by the self-check."""
import datetime as dt
from types import SimpleNamespace

import httpx
import pytest

from jarvis.skills import SkillContext, SkillError
from jarvis.skills import blog


# ---- Blogger calls: retry once, renew a refused token once ---------------------------------------------------------

class Auth:
    def __init__(self):
        self.forced = 0

    def headers(self, force=False):
        self.forced += bool(force)
        return {"Authorization": "Bearer " + ("new" if force else "old")}


class Resp:
    def __init__(self, status, body=b'{"ok": 1}'):
        self.status_code, self.content, self.text = status, body, body.decode()

    def json(self):
        import json
        return json.loads(self.content)


@pytest.fixture
def api(monkeypatch, memory):
    auth = Auth()
    monkeypatch.setattr(blog, "google_auth", lambda cfg: auth)
    calls = []

    def run(*answers, method="GET"):
        todo = list(answers)

        def fake(m, url, headers=None, **kw):
            calls.append((m, headers["Authorization"]))
            a = todo.pop(0)
            if isinstance(a, Exception):
                raise a
            return Resp(a) if isinstance(a, int) else a
        monkeypatch.setattr(blog.httpx, "request", fake)
        ctx = SkillContext(config={"blog": {"blogger_blog_id": "B"}}, memory=memory)
        return blog.blogger_request(ctx, method, "/posts")
    return SimpleNamespace(run=run, calls=calls, auth=auth)


def test_a_token_google_refuses_is_renewed_once_and_the_call_goes_through(api):
    assert api.run(401, 200) == {"ok": 1}
    assert api.auth.forced == 1 and [c[1] for c in api.calls] == ["Bearer old", "Bearer new"]


def test_a_sign_in_that_stays_refused_says_how_to_reconnect(api):
    with pytest.raises(SkillError) as e:
        api.run(401, 401)
    assert "even after I renewed it" in str(e.value) and "connect my Google account" in str(e.value)
    assert len(api.calls) == 2


def test_a_network_blip_or_server_error_is_retried_once(api):
    assert api.run(httpx.ConnectError("down"), 200) == {"ok": 1}
    api.calls.clear()
    assert api.run(503, 200) == {"ok": 1} and len(api.calls) == 2
    api.calls.clear()
    with pytest.raises(SkillError):
        api.run(503, 503)
    assert len(api.calls) == 2


def test_a_post_is_never_repeated(api):
    with pytest.raises(SkillError) as e:
        api.run(httpx.ConnectError("down"), 200, method="POST")
    assert "couldn't reach Blogger" in str(e.value) and len(api.calls) == 1


# ---- duplicate drafts --------------------------------------------------------------------------------------------

def _draft(id, title, content, mins_ago):
    ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=mins_ago)).isoformat().replace("+00:00", "Z")
    return {"id": id, "title": title, "content": content, "updated": ts}


def test_exact_duplicate_drafts_are_deleted_keeping_one_and_tonys_own(memory, monkeypatch):
    from jarvis import repair
    items = [_draft("1", "Black Stars win", "<p>Story A</p>", 300),
             _draft("2", "Black  stars WIN", "<p>Story  A</p>", 200),   # same title + text: an extra copy
             _draft("3", "Black Stars win", "<p>Story A</p>", 100),     # Tony's records use this one: kept
             _draft("4", "Black Stars win", "<p>A different text</p>", 300),   # same title, other text: kept
             _draft("5", "Cedi falls", "<p>B</p>", 300),
             _draft("6", "Cedi falls", "<p>B</p>", 5)]                  # a copy touched 5 min ago: the pair is left alone
    deleted = []

    def api(ctx, method, path, **kw):
        if method == "DELETE":
            deleted.append(path)
            items[:] = [i for i in items if f"/posts/{i['id']}" != path]
            return {}
        return {"items": list(items)}
    monkeypatch.setattr("jarvis.skills.blog.blogger_request", api)
    monkeypatch.setattr(repair, "_my_draft_ids", lambda ctx: {"3"})
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "B"}}, memory=memory)
    [p] = repair._empty_drafts(SimpleNamespace(cfg=ctx.config), ctx)
    assert p.id == "blog.duplicate_drafts" and p.safe and "2 draft(s)" in p.what
    out = p.apply()
    assert sorted(deleted) == ["/posts/1", "/posts/2"] and "deleted 2 duplicate" in out
    assert not p.still()
    assert {i["id"] for i in items} == {"3", "4", "5", "6"}
    log = repair.cleaner_log_path().read_text()
    assert "deleted draft 1 (exact copy of another draft): Black Stars win" in log and "draft 2" in log


def test_a_failed_delete_is_logged_and_reported(memory, monkeypatch):
    from jarvis import repair
    items = [_draft("1", "", "", 120)]

    def api(ctx, method, path, **kw):
        if method == "DELETE":
            raise SkillError("Blogger API error 500")
        return {"items": list(items)}
    monkeypatch.setattr("jarvis.skills.blog.blogger_request", api)
    monkeypatch.setattr(repair, "_my_draft_ids", lambda ctx: set())
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "B"}}, memory=memory)
    [p] = repair._empty_drafts(SimpleNamespace(cfg=ctx.config), ctx)
    with pytest.raises(SkillError):
        p.apply()
    assert "stopped after 0 (empty, untitled): SkillError: Blogger API error 500" in repair.cleaner_log_path().read_text()


# ---- the saved Blogger report -----------------------------------------------------------------------------------

def test_the_report_file_has_the_time_the_numbers_and_the_errors(tmp_path):
    text = "Blogger's totals: 7 days 900\nAdSense: unavailable (not set up)\nDrafts in Blogger right now: 12"
    where = blog.save_blogger_report(text, tmp_path)
    saved = (tmp_path / "blogger_report.txt").read_text()
    assert str(tmp_path / "blogger_report.txt") in where
    assert saved.startswith("Blogger report, " + dt.datetime.now().strftime("%Y-%m-%d"))
    assert "Drafts in Blogger right now: 12" in saved and "Errors:\n- AdSense: unavailable (not set up)" in saved


def test_blog_stats_can_save_the_report(memory, monkeypatch, tmp_path):
    monkeypatch.setattr(blog, "dashboard_stats", lambda c: {})
    monkeypatch.setattr(blog, "blogger_live_posts", lambda c, since=None: [])
    monkeypatch.setattr(blog, "blogger_draft_posts", lambda c: [{}] * 12)
    monkeypatch.setattr(blog, "adsense_report", lambda c, r: (_ for _ in ()).throw(SkillError("not set up")))

    def api(ctx, method, path, **kw):
        if path == "/pageviews":
            raise SkillError("couldn't reach Blogger (ConnectError)")
        return {"posts": {"totalItems": 40}}
    monkeypatch.setattr(blog, "blogger_request", api)
    ctx = SkillContext(config={"blog": {"blogger_blog_id": "B"}}, memory=memory)
    out = blog.BlogStats(ctx).run(save=True)
    assert "Drafts in Blogger right now: 12" in out and "Saved to" in out
    saved = (tmp_path / "Tony Reports" / "blogger_report.txt").read_text()
    assert "Live posts in total: 40" in saved and "- Blogger's totals: unavailable" in saved


# ---- self-written skills disabled for a missing self.run_tool come back ---------------------------------------------

FIXER = '''from jarvis.skills.base import Skill


class FixBlogIssues(Skill):
    name = "fix_blog_issues"
    description = "Clean up blog drafts."
    parameters = {"type": "object", "properties": {}}
    risky = True

    def run(self) -> str:
        return "blog " + str(self.config.get("blog", {}).get("blogger_blog_id")) + ": " + self.run_tool("fix_problems")
'''


def _quarantined(d, stem, attr, src=FIXER):
    box = d / "_disabled"
    box.mkdir(parents=True, exist_ok=True)
    q = box / f"{stem}-20261210-101500.py"
    q.write_text(f"# auto-disabled: AttributeError: 'FixBlogIssues' object has no attribute '{attr}'\n" + src)
    return q


def test_a_skill_disabled_for_using_run_tool_is_put_back_and_loads(tmp_path, memory):
    from jarvis.skills.custom import RESTORE_VERSION, RESTORED, load_custom_skills
    d = tmp_path / "skills"
    q = _quarantined(d, "fix_blog_issues", "run_tool")

    class Fixer:
        name = "fix_problems"

        def is_risky(self, args):
            return False

        def run(self, **kw):
            return "nothing to fix"
    ctx = SkillContext(config={"self_extend": {"dir": str(d)}, "blog": {"blogger_blog_id": "9"}}, memory=memory)
    ctx.registry = SimpleNamespace(skills={"fix_problems": Fixer()}, get=lambda n: Fixer() if n == "fix_problems" else None)
    [sk] = load_custom_skills(ctx)
    assert RESTORED == ["fix_blog_issues"] and (d / "fix_blog_issues.py").read_text() == FIXER
    assert not q.exists() and q.with_name(q.name + f".restored{RESTORE_VERSION}").exists()
    assert sk.run() == "blog 9: nothing to fix"
    # broken again later and disabled again: not put back a second time
    (d / "fix_blog_issues.py").unlink()
    _quarantined(d, "fix_blog_issues", "run_tool").rename(d / "_disabled" / "fix_blog_issues-20261211-090000.py")
    assert load_custom_skills(ctx) == [] and RESTORED == []


def test_a_skill_still_missing_something_stays_disabled(tmp_path, memory):
    from jarvis.skills.custom import RESTORED, load_custom_skills
    d = tmp_path / "skills"
    _quarantined(d, "a", "tools", FIXER.replace("self.run_tool", "self.tools.run"))          # still not a thing
    _quarantined(d, "b", "run_tool", FIXER.replace("self.run_tool", "self.helper"))          # something else missing
    _quarantined(d, "c", "session")                                                           # never a skill's
    ctx = SkillContext(config={"self_extend": {"dir": str(d)}}, memory=memory)
    assert load_custom_skills(ctx) == [] and RESTORED == []
    assert not any(d.glob("*.py"))


def test_the_self_check_names_an_installed_skill_that_would_crash(tmp_path, memory):
    from jarvis import selfcheck
    from jarvis.skills.custom import load_custom_skills
    d = tmp_path / "skills"
    d.mkdir()
    (d / "checker.py").write_text(FIXER.replace("self.run_tool", "self.blogger.call"))
    ctx = SkillContext(config={"self_extend": {"dir": str(d)}}, memory=memory)
    assert len(load_custom_skills(ctx)) == 1
    [(status, area, text)] = selfcheck._my_skills(SimpleNamespace(cfg=ctx.config))
    assert status == "WARN" and "1 of 1 need fixing: checker (loaded, but will crash when run: uses self.blogger" in text
