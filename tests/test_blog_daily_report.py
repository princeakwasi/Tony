"""Tony kept asking for an auto draft cleaner that runs by itself and a daily Blogger report "without errors".
The cleaner already ran every half hour inside self-repair but had no name Tony could find or run; now it does
(clean_blogger_drafts). The daily report is new: every evening, read from Blogger with no browser, each part on its own
(a failing part goes under Errors, the rest still comes), saved to a file and summed up in one line. Tony's own skills
can also pass a tool's arguments to run_tool as one dict."""
import datetime as dt
import re
from types import SimpleNamespace

import pytest

from jarvis import blog_report, repair
from jarvis.skills import SkillContext, SkillError
from jarvis.skills import blog


@pytest.fixture
def ctx(memory):
    return SkillContext(config={"blog": {"blogger_blog_id": "B", "drafts_per_day": 12}}, memory=memory)


@pytest.fixture
def blogger(monkeypatch):
    """Blogger as it answers on a normal evening; `fail` names parts to break."""
    fail: set = set()
    now = dt.datetime.now().astimezone()

    def need(part):
        if part in fail:
            raise SkillError(f"couldn't reach Blogger (ConnectError on {part})")

    def drafts(c):
        need("drafts")
        return [{}] * 14

    def live(c, since=None):
        need("live")
        return [{"title": "Black Stars win", "published": (now - dt.timedelta(hours=2)).isoformat(timespec="seconds")},
                {"title": "Cedi steady", "published": (now - dt.timedelta(days=3)).isoformat(timespec="seconds")}]

    def request(c, method, path, **kw):
        if path == "/pageviews":
            need("pageviews")
            return {"counts": [{"timeRange": "SEVEN_DAYS", "count": "900"},
                               {"timeRange": "THIRTY_DAYS", "count": "3200"}]}
        need("blog")
        return {"posts": {"totalItems": 41}}

    def views(c):
        need("views")
        return "Today so far: 126 views. Yesterday: 300. All time: 12,636.", {"count": 126, "exact": True}, 12636

    monkeypatch.setattr(blog, "blogger_draft_posts", drafts)
    monkeypatch.setattr(blog, "blogger_live_posts", live)
    monkeypatch.setattr(blog, "blogger_request", request)
    monkeypatch.setattr(blog, "local_only_drafts", lambda c: [{}] * 3)
    monkeypatch.setattr("jarvis.blog_views.report", views)
    return fail


def test_the_report_has_every_part_and_no_errors(ctx, blogger):
    rep = blog_report.build(ctx)
    t = rep["text"]
    for want in ("Drafts in Blogger: 14", "Drafts still on this computer (going into Blogger by themselves): 3",
                 "Published in the last 24 hours: 1 (Black Stars win)", "Published in the last 7 days: 2",
                 "Live posts in total: 41", "Today so far: 126 views", "Views over 7 days: 900, 30 days: 3,200",
                 "Draft cleaner (runs by itself every half hour): nothing to delete", "News drafts written today: 0 of 12",
                 "Errors: none"):
        assert want in t, want
    assert t.startswith("Blogger report, " + dt.date.today().isoformat())
    assert rep["summary"] == ("📊 Blogger today: 14 drafts in Blogger, 1 published today, 126 views today, "
                              "0/12 news drafts written.")


def test_a_part_that_fails_is_listed_and_the_rest_still_comes(ctx, blogger):
    blogger.update({"drafts", "pageviews"})
    rep = blog_report.build(ctx)
    assert "Drafts in Blogger:" not in rep["text"] and "Published in the last 24 hours: 1" in rep["text"]
    assert "Errors:\n- drafts in Blogger: couldn't reach Blogger (ConnectError on drafts)" in rep["text"]
    assert "- views: couldn't reach Blogger (ConnectError on pageviews)" in rep["text"]
    assert "Today so far: 126 views" in rep["text"]          # read before the 7/30-day totals failed
    assert "2 part(s) couldn't be read (drafts in Blogger; views)" in rep["summary"]


def test_saved_as_the_newest_and_one_per_day_old_ones_cleared(tmp_path):
    hist = tmp_path / "Blogger"
    hist.mkdir()
    (hist / "blogger_report-2026-01-01.txt").write_text("old")
    (hist / "blogger_report-2026-12-01.txt").write_text("recent")
    path = blog_report.save("REPORT", dt.date(2026, 12, 14), tmp_path)
    assert path == tmp_path / "blogger_report.txt" and path.read_text() == "REPORT\n"
    assert (hist / "blogger_report-2026-12-14.txt").read_text() == "REPORT\n"
    assert not (hist / "blogger_report-2026-01-01.txt").exists() and (hist / "blogger_report-2026-12-01.txt").exists()


def test_the_evening_run_saves_and_sends_one_line(ctx, blogger, tmp_path):
    said = []
    blog_report.daily(ctx, said.append)
    [line] = said
    assert line.startswith("📊 Blogger today: 14 drafts in Blogger") and "Full report:" in line
    assert (tmp_path / "Tony Reports" / "blogger_report.txt").read_text().startswith("Blogger report, ")
    blog_report.daily(SkillContext(config={"blog": {}}, memory=ctx.memory), said.append)   # no blog: nothing
    assert len(said) == 1


def test_the_report_tool_and_its_settings(ctx, blogger):
    out = blog.BlogDailyReport(ctx).run()
    assert "Drafts in Blogger: 14" in out and "Saved to " in out and "every day at 21:30" in out
    assert blog_report.settings({"blog": {"daily_report_time": "20:15"}}) == {"on": True, "time": "20:15"}
    assert blog_report.settings({"blog": {"daily_report": "off", "daily_report_time": "late"}}) == \
        {"on": False, "time": "21:30"}


def _log(lines):
    p = repair.cleaner_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")


def test_the_cleaner_record_counts_the_last_day_only():
    now = dt.datetime(2026, 12, 14, 21, 30)
    _log(["2026-12-12 10:00:00 deleted draft 9 (empty, untitled): (untitled)",            # too old
          "2026-12-14 02:00:00 deleted draft 1 (empty, untitled): (untitled)",
          "2026-12-14 02:00:01 deleted draft 2 (exact copy of another draft): Black Stars win",
          "2026-12-14 09:00:00 deleted draft 3 (exact copy of another draft): Cedi steady",
          "2026-12-14 12:00:00 stopped after 0 (empty, untitled): SkillError: Blogger API error 500",
          "garbage"])
    rec = blog_report.cleaner_record(now=now)
    assert (rec["empty"], rec["duplicate"], rec["last"]) == (1, 2, "2026-12-14 12:00:00")
    assert rec["failed"] == ["stopped after 0 (empty, untitled): SkillError: Blogger API error 500"]
    line = blog_report.cleaner_line(rec)
    assert "deleted 3 stray draft(s) in the last 24 hours (1 empty, 2 duplicate)" in line and "1 attempt(s) failed" in line


def _draft(id, title, content, mins_ago):
    ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=mins_ago)).isoformat().replace("+00:00", "Z")
    return {"id": id, "title": title, "content": content, "updated": ts}


def test_the_cleaner_runs_on_demand(ctx, monkeypatch):
    items = [_draft("1", "", "", 120), _draft("2", "Story", "<p>x</p>", 300), _draft("3", "Story", "<p>x</p>", 200),
             _draft("4", "Real", "<p>text</p>", 300)]

    def api(c, method, path, **kw):
        if method == "DELETE":
            items[:] = [i for i in items if f"/posts/{i['id']}" != path]
            return {}
        return {"items": list(items)}
    monkeypatch.setattr(blog, "blogger_request", api)
    monkeypatch.setattr(repair, "_my_draft_ids", lambda c: set())
    out = blog.CleanBloggerDrafts(ctx).run()
    assert "Deleted 1 empty untitled draft(s)" in out and "deleted 1 duplicate draft(s)" in out
    assert "deleted 2 stray draft(s) in the last 24 hours (1 empty, 1 duplicate)" in out
    assert {i["id"] for i in items} == {"3", "4"}
    assert "nothing to delete" in blog.CleanBloggerDrafts(ctx).run()
    assert not blog.CleanBloggerDrafts(ctx).is_risky({})


def test_a_failed_cleanup_is_said_not_hidden(ctx, monkeypatch):
    def api(c, method, path, **kw):
        if method == "DELETE":
            raise SkillError("Blogger API error 500")
        return {"items": [_draft("1", "", "", 120)]}
    monkeypatch.setattr(blog, "blogger_request", api)
    monkeypatch.setattr(repair, "_my_draft_ids", lambda c: set())
    assert "Couldn't delete: empty drafts: SkillError: Blogger API error 500" in repair.clean_drafts_now(ctx)


# ---- Tony finds them by name ---------------------------------------------------------------------------------------

class NoEmbed:
    def embed(self, xs):
        return []


@pytest.fixture(scope="module")
def registry():
    from jarvis.skills import SkillRegistry
    return SkillRegistry.discover(SkillContext(config={}, memory=None, router=None), NoEmbed())


def _direct(registry, text):
    return [s.name for s in registry.skills.values()
            if getattr(s, "direct", "") and not s.is_risky({}) and re.search(s.direct, text, re.I)]


@pytest.mark.parametrize("text,tool", [
    ("pull the daily Blogger report", "blog_daily_report"),
    ("daily blogger report on drafts, published posts and views", "blog_daily_report"),
    ("report on drafts published and views today", "blog_daily_report"),
    ("clean the empty and duplicate drafts", "clean_blogger_drafts"),
    ("run the auto draft cleaner", "clean_blogger_drafts")])
def test_requests_reach_the_new_tools(registry, text, tool):
    assert tool in [s.name for s in registry.select(text, 6)], text


def test_shortcuts_dont_clash(registry):
    assert _direct(registry, "pull the daily Blogger report") == ["blog_daily_report"]
    assert _direct(registry, "full blogger report") == ["blogger_report"]
    assert _direct(registry, "what is the daily limit for drafts") == ["blog_queue_status"]


def test_tony_knows_they_run_by_themselves(memory):
    from jarvis import daily_drafts
    line = daily_drafts.prompt_line({"blog": {}}, memory)
    assert "clean_blogger_drafts" in line and "blog_daily_report" in line


# ---- run_tool takes the arguments as one dict too --------------------------------------------------------------------

def test_run_tool_takes_a_dict(memory):
    from jarvis.skills.base import Skill

    class Fixer(Skill):
        name, description = "fix_problems", "repairs"

        def run(self, action="find", name=""):
            return f"{action}/{name}"

    class Mine(Skill):
        name, description, risky = "mine", "mine", True

        def run(self):
            return ""

    c = SkillContext(config={}, memory=memory)
    c.registry = SimpleNamespace(get={"fix_problems": Fixer(c)}.get, skills={})
    me = Mine(c)
    assert me.run_tool("fix_problems", {"action": "list", "name": "x"}) == "list/x"
    assert me.run_tool("fix_problems", {"action": "list"}, name="y") == "list/y"
    with pytest.raises(SkillError):
        me.run_tool("fix_problems", "list")
