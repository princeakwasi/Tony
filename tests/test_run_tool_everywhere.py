"""Tony keeps saying his blog skills still miss `run_tool`. self.run_tool existed, but a self-written skill may reach for
it another way: self.ctx.run_tool(...), kit.run_tool(...) or `from jarvis.skills.base import run_tool`. Each of those
crashed, got the skill disabled, and the restore (which put back skills disabled for a missing self.run_tool) would put
it back only to see it crash again, then never retry. Now all three work (with the same approval rule as
self.run_tool), skills disabled for any of them are put back once more, a new skill using a ctx/kit name that doesn't
exist is sent back before it's installed, and Tony's context and list_custom_skills say the real state."""
from types import SimpleNamespace

import pytest

from jarvis.skills import SkillContext, SkillError
from jarvis.skills.base import Skill
from jarvis.skills.custom import (RESTORED, disabled_skills, load_custom_skills, prompt_line, restore_quarantined,
                                  validate_skill_source)


class Fixer(Skill):
    name, description = "fix_problems", "repairs"

    def is_risky(self, args):
        return args.get("action") == "fix"

    def run(self, action="find"):
        return f"fix_problems:{action}"


class Registry:
    def __init__(self, *skills):
        self.skills = {s.name: s for s in skills}

    def get(self, name):
        return self.skills.get(name)


@pytest.fixture
def ctx(memory):
    c = SkillContext(config={"blog": {"blogger_blog_id": "5"}}, memory=memory)
    c.registry = Registry(Fixer(c))
    return c


def _skill(ctx, body, risky=False):
    ns: dict = {}
    exec("from jarvis.skills.base import Skill, run_tool\nfrom jarvis.skills import kit\n"
         "class S(Skill):\n    name = 's'\n    description = 'd'\n    risky = " + str(risky) + "\n"
         "    def run(self):\n        return " + body + "\n", ns)
    return ns["S"](ctx)


@pytest.mark.parametrize("call", ['self.ctx.run_tool("fix_problems")', 'kit.run_tool("fix_problems")',
                                  'run_tool("fix_problems")', 'self.run_tool("fix_problems", {"action": "find"})'])
def test_every_way_a_skill_calls_run_tool_works(ctx, call):
    assert _skill(ctx, call).run() == "fix_problems:find"


@pytest.mark.parametrize("call", ['self.ctx.run_tool("fix_problems", action="fix")',
                                  'kit.run_tool("fix_problems", action="fix")'])
def test_the_approval_rule_holds_whichever_way(ctx, call):
    with pytest.raises(SkillError) as e:
        _skill(ctx, call).run()
    assert "set risky = True" in str(e.value)
    assert _skill(ctx, call, risky=True).run() == "fix_problems:fix"


def test_outside_a_skill(ctx):
    from jarvis.skills import kit
    with pytest.raises(SkillError) as e:
        kit.run_tool("fix_problems")
    assert "inside a skill's run()" in str(e.value)
    assert ctx.run_tool("fix_problems") == "fix_problems:find"         # tools' own code: never risky
    with pytest.raises(SkillError):
        ctx.run_tool("fix_problems", action="fix")


# ---- disabled skills come back --------------------------------------------------------------------------------------

SRC = '''from jarvis.skills.base import Skill
from jarvis.skills import kit


class BlogIssueFixer(Skill):
    name = "{name}"
    description = "Fix blog issues."
    parameters = {{"type": "object", "properties": {{}}}}

    def run(self) -> str:
        return {call}
'''


def _put(d, stem, head, call='self.ctx.run_tool("fix_problems")'):
    box = d / "_disabled"
    box.mkdir(parents=True, exist_ok=True)
    q = box / f"{stem}-20261214-093000.py"
    q.write_text(f"# auto-disabled: {head}\n" + SRC.format(name=stem, call=call))
    return q


def test_skills_disabled_for_any_run_tool_route_are_put_back(tmp_path, ctx):
    d = tmp_path / "skills"
    _put(d, "blog_issue_fixer", "AttributeError: 'SkillContext' object has no attribute 'run_tool'")
    _put(d, "fix_blog_issues", "AttributeError: module 'jarvis.skills.kit' has no attribute 'run_tool'",
         'kit.run_tool("fix_problems")')
    _put(d, "draft_status_checker", "ImportError: cannot import name 'run_tool' from 'jarvis.skills.base' (x.py)",
         'self.run_tool("fix_problems")')
    old = _put(d, "sync_cleaner", "AttributeError: 'SyncCleaner' object has no attribute 'run_tool'")
    old.with_name(old.name.replace("093000", "080000") + ".restored").write_text("put back once by the last version")
    ctx.config["self_extend"] = {"dir": str(d)}
    skills = load_custom_skills(ctx)
    assert sorted(RESTORED) == ["blog_issue_fixer", "draft_status_checker", "fix_blog_issues", "sync_cleaner"]
    assert sorted(s.run() for s in skills) == ["fix_problems:find"] * 4
    assert disabled_skills(d) == {}
    # broken again later: not put back a third time under the same rules
    (d / "sync_cleaner.py").unlink()
    _put(d, "sync_cleaner", "AttributeError: 'SkillContext' object has no attribute 'run_tool'")
    assert restore_quarantined(d) == []
    assert "sync_cleaner" in disabled_skills(d)


def test_still_missing_something_stays_disabled(tmp_path):
    d = tmp_path / "skills"
    _put(d, "a", "AttributeError: 'SkillContext' object has no attribute 'blogger'")      # not a thing
    _put(d, "b", "AttributeError: module 'os' has no attribute 'run_tool'")                # not Tony's module
    _put(d, "c", "AttributeError: 'SkillContext' object has no attribute 'run_tool'",
         'self.ctx.run_tool("x") + kit.delete_draft(1)')                                   # something else missing
    assert restore_quarantined(d) == []
    assert set(disabled_skills(d)) == {"a", "b", "c"}


# ---- caught before it's installed -----------------------------------------------------------------------------------

def test_a_ctx_or_kit_name_that_doesnt_exist_is_sent_back():
    errs = validate_skill_source(SRC.format(name="x", call='self.ctx.blogger.list() + kit.delete_draft(1)'))["errors"]
    [e] = [e for e in errs if "which doesn't exist" in e]
    assert "self.ctx.blogger (line 11)" in e and "kit.delete_draft (line 11)" in e
    assert any("kit has" in e and "run_tool" in e for e in errs)
    ok = validate_skill_source(SRC.format(name="x", call='self.ctx.run_tool("a") + kit.run_tool("b") + '
                                                         'str(self.ctx.config) + kit.key("A_KEY")'))
    assert ok["ok"], ok["errors"]


# ---- Tony sees the real state ---------------------------------------------------------------------------------------

def test_the_real_state_is_in_tonys_context_and_listing(tmp_path, ctx):
    from jarvis.skills.meta import ListCustomSkills
    d = tmp_path / "skills"
    _put(d, "blog_issue_fixer", "AttributeError: 'SkillContext' object has no attribute 'run_tool'")
    _put(d, "old_one", "NameError: name 'requests' is not defined")
    ctx.config["self_extend"] = {"dir": str(d)}
    load_custom_skills(ctx)
    line = prompt_line(ctx.config)
    assert "already have self.run_tool" in line and "nothing needs adding" in line
    assert "Put back at this start (they work again): blog_issue_fixer." in line
    assert "Disabled (crashed): old_one (NameError: name 'requests' is not defined)" in line
    listing = ListCustomSkills(SimpleNamespace(config=ctx.config, registry=None)).run()
    assert "- blog_issue_fixer  (" in listing and "Put back at this start" in listing
    assert "- old_one: NameError: name 'requests' is not defined" in listing
    empty = prompt_line({"self_extend": {"dir": str(tmp_path / "none")}})   # said even with none installed
    assert "already have self.run_tool" in empty and "Disabled" not in empty


def test_asking_about_run_tool_gets_the_live_check(ctx):
    import re

    from jarvis.skills import SkillRegistry
    from jarvis.skills.meta import SkillToolkit

    class NoEmbed:
        def embed(self, xs):
            return []
    reg = SkillRegistry.discover(SkillContext(config={}, memory=None, router=None), NoEmbed())
    for text in ("Have you added run_tool configuration", "Tony can't see run_tool", "is run tool there?"):
        hits = [s.name for s in reg.skills.values()
                if getattr(s, "direct", "") and not s.is_risky({}) and re.search(s.direct, text, re.I)]
        assert hits == ["skill_toolkit"], (text, hits)
    out = SkillToolkit(ctx).run()
    assert out.startswith("Yes: run_tool is there, checked just now") and "doesn't appear in my tool list" in out
    assert out.count("✅") == 5 and "MISSING" not in out
