"""Tony's self-check: "3 of 50 need fixing: add_terms_conditions_page and auto_share use self.context;
auto_share_immediate uses self.get_recently_published and self.run_skill. Ask me to fix it." Now self.context (= self.ctx)
and self.run_skill (= self.run_tool) simply work, and a skill that still can't run is rewritten by Tony himself after
the user's yes: checked like create_skill, no new risky parts, still asking before it runs if it did, old version kept."""
from types import SimpleNamespace

import pytest

from jarvis import repair, skill_repair
from jarvis.llm.client import AssistantMessage
from jarvis.skills import SkillContext, SkillError
from jarvis.skills.base import Skill
from jarvis.skills.custom import SUSPECT, load_custom_skills, validate_skill_source

HEAD = '''from jarvis.skills.base import Skill, SkillError


class {cls}(Skill):
    name = "{name}"
    description = "Share the newest blog post on Facebook and X."
    parameters = {{"type": "object", "properties": {{}}}}
    risky = True

    def run(self) -> str:
'''

TERMS = HEAD.format(cls="AddTermsConditionsPage", name="add_terms_conditions_page") + '''        blog = self.context.config.get("blog", {}).get("blogger_blog_id", "")
        return "blog " + blog + ": " + self.context.run_tool("blog_posts", status="published")
'''
IMMEDIATE = HEAD.format(cls="AutoShareImmediate", name="auto_share_immediate") + '''        posts = self.get_recently_published()
        return self.run_skill("share_blog_post", post=posts[0])
'''
FIXED = HEAD.format(cls="AutoShareImmediate", name="auto_share_immediate") + '''        listing = self.run_tool("blog_posts", status="published")
        return self.run_tool("share_blog_post", post=listing.splitlines()[0])
'''


class BlogPosts(Skill):
    name, description = "blog_posts", "List the blog's drafts awaiting approval and recently published posts."
    parameters = {"type": "object", "properties": {"status": {"type": "string", "enum": ["draft", "published"]}}}

    def run(self, status="all"):
        return "#7 [published] Black Stars win"


class Share(Skill):
    name, description, risky = "share_blog_post", "Share a published blog post on Facebook and X.", True
    parameters = {"type": "object", "properties": {"post": {"type": "string"}}}

    def run(self, post=""):
        return f"shared {post}"


class Router:
    """Code-writing models answering in turn."""

    def __init__(self, *answers):
        self.answers, self.prompts, self.last_used = list(answers), [], {}
        self.chains = {"chat": [SimpleNamespace(label="m1"), SimpleNamespace(label="m2"), SimpleNamespace(label="m3")]}

    def chat(self, role, messages, **kw):
        if not self.answers:
            raise RuntimeError("no other model left")
        self.prompts.append(messages[-1]["content"])
        self.last_used[role] = f"groq/model{len(self.prompts)}"
        return AssistantMessage(content=self.answers.pop(0))


def block(code, name="auto_share_immediate"):
    return f"=== FILE: {name}.py ===\n{code}=== END FILE ===\n"


class Registry:
    def __init__(self, *skills):
        self.skills = {s.name: s for s in skills}

    def get(self, name):
        return self.skills.get(name)

    def add(self, skills):
        for s in skills:
            self.skills[s.name] = s

    def select(self, text, n):
        return list(self.skills.values())[:n]


@pytest.fixture
def setup(tmp_path, memory):
    d = tmp_path / "skills"
    d.mkdir()
    ctx = SkillContext(config={"self_extend": {"dir": str(d)}, "blog": {"blogger_blog_id": "77"}}, memory=memory)
    ctx.registry = Registry(BlogPosts(ctx), Share(ctx))
    return SimpleNamespace(d=d, ctx=ctx)


def test_self_context_and_run_skill_just_work(setup):
    (setup.d / "add_terms_conditions_page.py").write_text(TERMS)
    [sk] = load_custom_skills(setup.ctx)
    assert sk.run() == "blog 77: #7 [published] Black Stars win"
    assert SUSPECT == {} and validate_skill_source(TERMS)["ok"]
    ns: dict = {}
    exec(HEAD.format(cls="S", name="s") + '        return self.run_skill("blog_posts", {"status": "published"})\n', ns)
    assert ns["S"](setup.ctx).run() == "#7 [published] Black Stars win"


def test_a_disabled_skill_that_used_self_context_comes_back(setup):
    box = setup.d / "_disabled"
    box.mkdir()
    (box / "auto_share-20261214-080000.py").write_text(
        "# auto-disabled: AttributeError: 'AutoShare' object has no attribute 'context'\n" + TERMS.replace(
            "add_terms_conditions_page", "auto_share"))
    from jarvis.skills.custom import RESTORED
    load_custom_skills(setup.ctx)
    assert RESTORED == ["auto_share"]


def test_only_the_really_broken_one_is_flagged(setup):
    (setup.d / "add_terms_conditions_page.py").write_text(TERMS)
    (setup.d / "auto_share_immediate.py").write_text(IMMEDIATE)
    load_custom_skills(setup.ctx)
    bad = skill_repair.broken(setup.ctx.config)
    assert list(bad) == ["auto_share_immediate"]
    assert skill_repair.short(bad["auto_share_immediate"]) == \
        "uses self.get_recently_published (line 11), which a skill doesn't have"


def test_tony_offers_to_rewrite_it_and_does_after_the_yes(setup):
    (setup.d / "auto_share_immediate.py").write_text(IMMEDIATE)
    load_custom_skills(setup.ctx)
    setup.ctx.router = Router(block(FIXED))
    [p] = repair._my_skills(SimpleNamespace(cfg=setup.ctx.config), setup.ctx)
    assert p.id == "skills.need_fixing" and not p.safe and p.fixable
    assert "auto_share_immediate (uses self.get_recently_published (line 11)" in p.what
    out = p.apply()
    assert out.startswith("rewrote auto_share_immediate") and not p.still()
    assert (setup.d / "auto_share_immediate.py").read_text() == FIXED
    assert any("auto_share_immediate" in f.name for f in (setup.d / "_history").iterdir())   # old version kept
    assert setup.ctx.registry.get("auto_share_immediate").run.__self__.__class__.__name__ == "AutoShareImmediate"
    prompt = setup.ctx.router.prompts[0]
    assert "self.get_recently_published" in prompt and "- blog_posts(status=['draft', 'published'])" in prompt
    assert "self.run_tool(\"tool_name\", arg=value)" in prompt and IMMEDIATE.strip() in prompt
    assert "auto_share_immediate" not in SUSPECT


@pytest.mark.parametrize("bad,why", [
    (FIXED.replace("    def run", "    import subprocess\n\n    def run"), "added something risky"),
    (FIXED.replace("    risky = True\n", ""), "stopped the skill asking before it runs"),
    (FIXED.replace('"auto_share_immediate"', '"share_now"'), "renamed the skill"),
    (IMMEDIATE, "get_recently_published")])
def test_a_rewrite_that_isnt_safe_is_never_installed(setup, bad, why):
    (setup.d / "auto_share_immediate.py").write_text(IMMEDIATE)
    setup.ctx.router = Router(block(bad))
    with pytest.raises(RuntimeError) as e:
        skill_repair.rewrite_all(setup.ctx, {"auto_share_immediate": "uses self.get_recently_published"})
    assert why in str(e.value)
    assert (setup.d / "auto_share_immediate.py").read_text() == IMMEDIATE


def test_an_unsafe_answer_goes_to_another_model(setup):
    (setup.d / "auto_share_immediate.py").write_text(IMMEDIATE)
    setup.ctx.router = Router(block(FIXED.replace("    risky = True\n", "")), block(FIXED))
    assert skill_repair.rewrite_all(setup.ctx, {"auto_share_immediate": "x"}).startswith("rewrote")
    assert len(setup.ctx.router.prompts) == 2


def test_the_self_check_says_it_plainly_and_offers_the_fix(setup):
    from jarvis import selfcheck
    (setup.d / "auto_share_immediate.py").write_text(IMMEDIATE)
    (setup.d / "add_terms_conditions_page.py").write_text(TERMS)
    load_custom_skills(setup.ctx)
    [(status, area, text)] = selfcheck._my_skills(SimpleNamespace(cfg=setup.ctx.config))
    assert status == "WARN" and "1 of 2 need fixing" in text
    assert "uses self.get_recently_published (line 11), which a skill doesn't have)" in text
    assert "Say “fix them” and I'll rewrite them myself" in text and "Ask me" not in text
