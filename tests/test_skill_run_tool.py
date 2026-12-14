"""Tony wrote FixBlogIssues / BlogIssueFixer / DraftStatusChecker himself, and they crashed: they used self.run_tool and
self.config, which a skill didn't have. Now a skill can run another of Tony's tools (self.run_tool, with the user's
approval kept for tools that change things), self.config / self.memory / self.router work as shortcuts, and a skill
that uses something it doesn't have is sent back to be fixed before it's installed instead of crashing later."""
import pytest

from jarvis.skills import SkillContext, SkillError
from jarvis.skills.base import Skill
from jarvis.skills.custom import _load_file, validate_skill_source

DRAFT_STATUS = '''from jarvis.skills.base import Skill, SkillError


class DraftStatusChecker(Skill):
    name = "draft_status_checker"
    description = "Check the blog drafts and clean up empty ones."
    parameters = {"type": "object", "properties": {}}
    risky = True

    def run(self) -> str:
        blog_id = self.config.get("blog", {}).get("blogger_blog_id", "")
        found = self.run_tool("fix_problems", action="fix")
        return f"blog {blog_id}: {found}"
'''


class Fixer(Skill):
    name, description, risky = "fix_problems", "repairs", False

    def is_risky(self, args):
        return args.get("action") == "fix"

    def run(self, action="find"):
        return f"fix_problems ran ({action})"


class Lookup(Skill):
    name, description = "blog_draft_count", "counts"

    def run(self):
        return "3 drafts"


class Registry:
    def __init__(self, *skills):
        self.skills = {s.name: s for s in skills}

    def get(self, name):
        return self.skills.get(name)


@pytest.fixture
def ctx(memory):
    c = SkillContext(config={"blog": {"blogger_blog_id": "777"}}, memory=memory, router=None)
    c.registry = Registry(Fixer(c), Lookup(c))
    return c


def test_tonys_own_skill_that_used_run_tool_and_config_now_works(ctx, tmp_path):
    path = tmp_path / "draft_status_checker.py"
    path.write_text(DRAFT_STATUS)
    assert validate_skill_source(DRAFT_STATUS)["ok"]
    (sk,) = _load_file(path, ctx)
    assert sk.run() == "blog 777: fix_problems ran (fix)"


def test_shortcuts_are_tonys_own_services(ctx):
    sk = Lookup(ctx)
    assert sk.config is ctx.config and sk.memory is ctx.memory and sk.router is None and sk.registry is ctx.registry
    with pytest.raises(AttributeError):
        sk.no_such_thing


def test_a_skills_own_attribute_wins_over_the_shortcut(ctx):
    class OwnMemory(Lookup):
        def __init__(self, c):
            super().__init__(c)
            self.memory = "mine"
    assert OwnMemory(ctx).memory == "mine"


def test_run_tool_runs_another_tool(ctx):
    assert Lookup(ctx).run_tool("fix_problems", action="find") == "fix_problems ran (find)"


def test_a_tool_that_changes_things_needs_the_calling_skill_to_ask_first(ctx):
    with pytest.raises(SkillError, match="set risky = True"):
        Lookup(ctx).run_tool("fix_problems", action="fix")


def test_an_unknown_tool_says_what_it_may_have_meant(ctx):
    with pytest.raises(SkillError, match="no tool called 'fix_problem'.*fix_problems"):
        Lookup(ctx).run_tool("fix_problem")


def test_a_skill_cant_write_skills_or_run_itself(ctx):
    class Maker(Skill):
        name, description = "create_skill", "x"
    ctx.registry.skills["create_skill"] = Maker(ctx)
    with pytest.raises(SkillError, match="can't be run from inside a skill"):
        Lookup(ctx).run_tool("create_skill", name="x", code="")
    with pytest.raises(SkillError, match="can't run itself"):
        ctx.registry.skills["blog_draft_count"].run_tool("blog_draft_count")


# ---- caught before it's installed -----------------------------------------------------------------------------

def test_using_something_a_skill_doesnt_have_is_sent_back(ctx):
    src = DRAFT_STATUS.replace("self.run_tool(", "self.tools.call(")
    rep = validate_skill_source(src)
    assert not rep["ok"]
    err = " ".join(rep["errors"])
    assert "self.tools (line 12)" in err and "self.run_tool(" in err and "self.ctx.config" in err


def test_what_the_skill_sets_or_defines_itself_is_fine():
    src = '''from jarvis.skills.base import Skill


class Counter(Skill):
    name = "counter"
    description = "counts"
    parameters = {"type": "object", "properties": {}}
    limit = 3

    def _helper(self):
        return self.limit

    def run(self) -> str:
        self.total = self._helper()
        self.total += 1
        return f"{self.total} {self.ctx.config} {self.memory} {self.name}"
'''
    assert validate_skill_source(src)["ok"], validate_skill_source(src)["errors"]
