import pytest

from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError, SkillRegistry
from jarvis.skills.custom import load_custom_skills, validate_skill_source
from jarvis.skills.meta import CreateSkill, ListCustomSkills, RemoveCustomSkill

GOOD = '''from jarvis.skills.base import Skill


class GreetByName(Skill):
    name = "greet_by_name"
    description = "Greet someone by name."
    keywords = "greet hello"
    parameters = {"type": "object", "properties": {"who": {"type": "string"}}, "required": ["who"]}

    def run(self, who: str) -> str:
        return f"Hello, {who}!"
'''


@pytest.fixture
def ctx(memory, embedder, tmp_path):
    cfg = {"self_extend": {"enabled": True, "dir": str(tmp_path / "skills")}}
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory), embedder)
    c = SkillContext(config=cfg, memory=memory, registry=reg)
    return c


# ---------- validation ----------
def test_validate_good_source():
    r = validate_skill_source(GOOD)
    assert r["ok"] and r["name"] == "greet_by_name" and not r["warnings"]


def test_validate_catches_structural_problems():
    assert "syntax error" in validate_skill_source("def oops(")["errors"][0]
    assert "exactly one Skill subclass" in " ".join(validate_skill_source("x = 1")["errors"])
    missing = validate_skill_source("from jarvis.skills.base import Skill\nclass S(Skill):\n    name='s'\n")
    assert any("description" in e for e in missing["errors"]) and any("run(" in e for e in missing["errors"])


def test_validate_flags_risky_without_blocking():
    src = ('from jarvis.skills.base import Skill\nimport subprocess\n'
           'class Danger(Skill):\n    name="danger"\n    description="d"\n    parameters={"type":"object","properties":{}}\n'
           '    def run(self):\n        return subprocess.run(["ls"]).returncode\n')
    r = validate_skill_source(src)
    assert r["ok"] and any("subprocess" in w for w in r["warnings"])  # loads, but the user is warned


def test_validate_bad_schema():
    src = ('from jarvis.skills.base import Skill\n'
           'class S(Skill):\n    name="s"\n    description="d"\n    parameters={"type":"nonsense"}\n'
           '    def run(self):\n        return "x"\n')
    assert any("JSON Schema" in e for e in validate_skill_source(src)["errors"])


# ---------- create_skill ----------
def test_create_skill_installs_and_runs(ctx, tmp_path):
    skill = CreateSkill(ctx)
    assert skill.risky and not skill.always_offer and skill.triggers  # offered only when the request is about skills
    desc = skill.describe_call({"name": "greet_by_name", "description": "Greet.", "code": GOOD})
    assert "NEW self-written skill 'greet_by_name'" in desc and "Hello, {who}" in desc
    out = skill.run(name="greet_by_name", description="Greet.", code=GOOD)
    assert "Installed new skill 'greet_by_name'" in out
    assert (tmp_path / "skills" / "greet_by_name.py").exists()
    installed = ctx.registry.get("greet_by_name")                 # usable immediately
    assert installed and installed.run(who="Ama") == "Hello, Ama!"


def test_create_skill_rejects_bad_code_and_dupes(ctx):
    skill = CreateSkill(ctx)
    with pytest.raises(SkillError, match="isn't valid"):
        skill.run(name="broken", description="d", code="class X: pass")
    with pytest.raises(SkillError, match="must match|name attribute"):
        skill.run(name="other_name", description="d", code=GOOD)  # class name attr != passed name
    skill.run(name="greet_by_name", description="d", code=GOOD)
    with pytest.raises(SkillError, match="already exists"):
        skill.run(name="greet_by_name", description="d", code=GOOD)


def test_create_skill_respects_disable_flag(memory, embedder, tmp_path):
    cfg = {"self_extend": {"enabled": False, "dir": str(tmp_path / "s")}}
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory), embedder)
    ctx = SkillContext(config=cfg, memory=memory, registry=reg)
    with pytest.raises(SkillError, match="turned off"):
        CreateSkill(ctx).run(name="greet_by_name", description="d", code=GOOD)


def test_broken_runtime_code_is_removed(ctx, tmp_path):
    crashes = GOOD.replace("from jarvis.skills.base import Skill\n",
                           "from jarvis.skills.base import Skill\nraise RuntimeError('boom at import')\n")
    with pytest.raises(SkillError, match="failed to load"):
        CreateSkill(ctx).run(name="greet_by_name", description="d", code=crashes)
    assert not (tmp_path / "skills" / "greet_by_name.py").exists()  # cleaned up, not left half-installed


def test_uninstalled_import_is_rejected_before_saving(ctx, tmp_path):
    uses_requests = GOOD.replace("from jarvis.skills.base import Skill\n",
                                 "from jarvis.skills.base import Skill\nimport a_module_that_does_not_exist_xyz\n")
    with pytest.raises(SkillError, match="aren't installed: a_module_that_does_not_exist_xyz"):
        CreateSkill(ctx).run(name="greet_by_name", code=uses_requests)
    assert not (tmp_path / "skills").exists() or not (tmp_path / "skills" / "greet_by_name.py").exists()
    # the approval prompt also warns up front, so the user isn't asked to approve code that can't load
    assert "validation will fail" in CreateSkill(ctx).describe_call({"name": "greet_by_name", "code": uses_requests})


def test_description_argument_is_optional(ctx):
    assert "Installed" in CreateSkill(ctx).run(name="greet_by_name", code=GOOD)


# ---------- list / remove / reload ----------
def test_list_and_remove(ctx, tmp_path):
    CreateSkill(ctx).run(name="greet_by_name", description="d", code=GOOD)
    assert "greet_by_name" in ListCustomSkills(ctx).run()
    assert "Removed" in RemoveCustomSkill(ctx).run(name="greet_by_name")
    assert ctx.registry.get("greet_by_name") is None
    assert not (tmp_path / "skills" / "greet_by_name.py").exists()
    with pytest.raises(SkillError):
        RemoveCustomSkill(ctx).run(name="greet_by_name")


def test_approved_skill_loads_on_next_start(memory, embedder, tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    (d / "greet_by_name.py").write_text(GOOD)
    cfg = {"self_extend": {"enabled": True, "dir": str(d)}}
    loaded = load_custom_skills(SkillContext(config=cfg, memory=memory))
    assert [s.name for s in loaded] == ["greet_by_name"]


def test_agent_can_create_skill_via_confirmation(memory, embedder, tmp_path):
    cfg = {"self_extend": {"enabled": True, "dir": str(tmp_path / "skills")}}
    ctx = SkillContext(config=cfg, memory=memory)
    reg = SkillRegistry.discover(ctx, embedder)
    ctx.registry = reg
    llm = ScriptedLLM([call("create_skill", __import__("json").dumps(
        {"name": "greet_by_name", "description": "Greet someone.", "code": GOOD})), "Done — I can greet people now."])
    approvals = []
    agent = Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]}), reg, memory,
                  confirm=lambda desc: approvals.append(desc) or True, top_k_skills=30, learn=False)
    out = agent.run("build yourself a skill to greet people by name")
    assert out == "Done — I can greet people now."
    assert approvals and "greet_by_name" in approvals[0]
    assert reg.get("greet_by_name").run(who="Yaw") == "Hello, Yaw!"  # registered live


def test_rejects_traversal_and_underscore_names(ctx, tmp_path):
    skill = CreateSkill(ctx)
    for bad in ("../evil", "_hidden", "has.dot", "has/slash", ""):
        with pytest.raises(SkillError, match="identifier"):
            skill.run(name=bad, description="d", code=GOOD.replace("greet_by_name", "x"))


def test_remove_cannot_escape_skills_dir(ctx, tmp_path):
    # a .py file sitting outside the skills dir must be untouchable via a traversal name
    outside = tmp_path / "important.py"
    outside.write_text("# do not delete me")
    with pytest.raises(SkillError, match="not a valid skill name"):
        RemoveCustomSkill(ctx).run(name="../important")
    assert outside.exists()
