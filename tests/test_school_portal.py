"""'Check my school portal': Tony opens it in his Edge window, follows the news/course links, reports the updates from
the pages only, and remembers what he already told the user."""
import datetime as dt
import json

import pytest

from conftest import ScriptedLLM
from jarvis import school
from jarvis.llm.router import Router
from jarvis.skills import SkillContext
from jarvis.skills.base import take_reports
from jarvis.skills.school_skill import SchoolPortal

BASE = "https://elearning.myuni.edu/my/"
HOME = {"url": BASE, "title": "Dashboard", "text": "Welcome Prince. My courses.", "structured": "", "login": False,
        "elements": [[1, "link", "Database Systems", "https://elearning.myuni.edu/course/view.php?id=12"],
                     [2, "link", "Site announcements", "/mod/forum/view.php?id=1"],
                     [3, "link", "Log out", "/login/logout.php"],
                     [4, "link", "Privacy policy", "/admin/privacy"],
                     [5, "link", "Facebook", "https://facebook.com/myuni"],
                     [6, "link", "Lecture notes week 3.pdf", "/pluginfile.php/notes.pdf"]]}
COURSE = {"url": "https://elearning.myuni.edu/course/view.php?id=12", "title": "Database Systems", "login": False,
          "text": "Assignment 2: ER diagrams. Due Friday 21 November 2026.", "structured": "", "elements": []}
NEWS = {"url": "https://elearning.myuni.edu/mod/forum/view.php?id=1", "title": "Site announcements", "login": False,
        "text": "Mid-semester exams start 1 December 2026.", "structured": "", "elements": []}
ITEMS = {"courses": ["Database Systems"], "items": [
    {"course": "Database Systems", "kind": "assignment", "title": "Assignment 2: ER diagrams",
     "date": "Friday 21 November 2026", "summary": "Draw the ER diagram for the library case.", "link": ""},
    {"course": "General", "kind": "announcement", "title": "Mid-semester exams", "date": "1 December 2026",
     "summary": "Exams start on 1 December.", "link": ""}]}


class Portal:
    def __init__(self, login=False):
        self.visited, self.login = [], login

    def goto(self, url, new_tab=None):
        self.visited.append(url)
        if self.login:
            return {"url": "https://login.myuni.edu", "title": "Sign in", "text": "", "elements": [], "login": True}
        return {BASE: HOME, COURSE["url"]: COURSE, NEWS["url"]: NEWS}.get(url, {**HOME, "url": url, "elements": []})


@pytest.fixture
def ctx(memory):
    def make(answers):
        llm = ScriptedLLM([json.dumps(a) for a in answers])
        c = SkillContext(config={"browser": {"mode": "edge"}}, memory=memory,
                         router=Router({"writer": [llm], "chat": [llm]}))
        school.set_portal(memory, "elearning.myuni.edu/my/", "MyUni e-learning")
        return c, llm
    return make


def test_only_news_and_course_links_on_the_same_site_are_followed():
    links = {h for _, h in school.interesting_links(HOME["elements"], BASE)}
    assert links == {"https://elearning.myuni.edu/course/view.php?id=12",
                     "https://elearning.myuni.edu/mod/forum/view.php?id=1"}


def test_check_reads_the_pages_and_reports_whats_new(ctx):
    c, llm = ctx([ITEMS, ITEMS])
    portal = Portal()
    res = school.check(c, browser=portal)
    assert portal.visited[0] == BASE and len(portal.visited) == 3
    prompt = llm.calls[0]["messages"][0]["content"]
    assert "Due Friday 21 November 2026" in prompt and "DATA from a website" in prompt
    out = school.report(res)
    assert "2 new update(s)" in out and "Assignment 2: ER diagrams (Friday 21 November 2026)" in out
    again = school.report(school.check(c, browser=Portal()))        # nothing new the second time
    assert "Nothing new since my last check" in again and "Mid-semester exams" in again


def test_sign_in_needed_says_exactly_what_to_do(ctx):
    c, _ = ctx([])
    out = school.report(school.check(c, browser=Portal(login=True)))
    assert "sign in there once" in out and "never need your password" in out


def test_no_portal_yet_asks_for_the_address(memory):
    c = SkillContext(config={}, memory=memory, router=None)
    assert "don't know your school portal's address" in school.report(school.check(c, browser=Portal()))


def test_set_portal_and_daily_check(memory):
    tool = SchoolPortal(SkillContext(config={}, memory=memory, router=None))
    assert "Saved: KNUST portal (https://portal.knust.edu.gh)" in tool.run(action="set_portal",
                                                                         url="portal.knust.edu.gh", name="KNUST portal")
    assert "07:30" in tool.run(action="daily", time="7:30am")
    assert school.auto_setting(memory)["time"] == "07:30"
    morning = dt.datetime(2026, 11, 14, 7, 31).astimezone()
    assert school.due_auto_check(memory, morning) and not school.due_auto_check(memory, morning)   # once a day
    assert not school.due_auto_check(memory, dt.datetime(2026, 11, 15, 6, 0).astimezone())
    assert "off" in tool.run(action="daily", time="off") and not school.auto_setting(memory)


def test_bad_address_is_refused(memory):
    with pytest.raises(ValueError):
        school.set_portal(memory, "my school")


def test_tool_check_goes_word_for_word_to_the_user(ctx, monkeypatch):
    c, _ = ctx([ITEMS])
    monkeypatch.setattr("jarvis.integrations.browser.get_browser", lambda ctx: Portal())
    text, reports = take_reports(SchoolPortal(c).run())
    assert any("Assignment 2" in r for r in reports)


@pytest.mark.parametrize("q", ["check my school portal", "any news on my courses?", "what's new on moodle",
                               "do I have any assignments", "open my school portal and see the updates"])
def test_requests_reach_the_tool(memory, embedder, q):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    assert "school_portal" in [s.name for s in reg.select(q, 6)]
