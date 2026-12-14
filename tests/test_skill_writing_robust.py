"""Tony writing his own skills, made robust: every check runs before the user is asked (mistakes go back to the model,
the user only sees code that passes); the checks catch the bugs that used to surface only on first use (run() not
matching its parameters, a forgotten import, a hard-coded key, a call that can hang, work done at start-up, no result
returned); a new skill is tried once before it's called installed, and a crash undoes the install with the failing
line; replace=true changes a skill in place with one approval, keeps the old version and puts it back if the new one
breaks; a skill that didn't load at start is reported, never silently missing; and `kit` gives his skills tested
building blocks (web requests with time limits and retries, keys asked for privately, saved data)."""
import json
import os
import time

import httpx
import pytest

from conftest import ScriptedLLM, call
from jarvis import selfcheck
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError, SkillRegistry, kit
from jarvis.skills import custom as custom_mod
from jarvis.skills import meta
from jarvis.skills.custom import LOAD_PROBLEMS, load_custom_skills, validate_skill_source
from jarvis.skills.meta import CreateSkill, ListCustomSkills, RemoveCustomSkill

HEAD = "from jarvis.skills.base import Skill, SkillError\n\n\n"


def skill(body: str, params: str = '{"type": "object", "properties": {"who": {"type": "string"}}, "required": ["who"]}',
          sig: str = "who: str", extra: str = "", head: str = HEAD) -> str:
    return (head + "class Greet(Skill):\n    name = \"greet\"\n    description = \"Greet someone.\"\n"
            f"    parameters = {params}\n{extra}\n    def run(self, {sig}) -> str:\n{body}\n")


GOOD = skill('        return f"Hello, {who}!"')
KIT_SKILL = '''from jarvis.skills.base import Skill, SkillError
from jarvis.skills import kit


class CediRate(Skill):
    name = "cedi_rate"
    description = "Today's cedi to dollar rate."
    parameters = {"type": "object", "properties": {"amount": {"type": "number"}}, "required": ["amount"]}

    def run(self, amount: float) -> str:
        data = kit.get_json("https://open.er-api.com/v6/latest/GHS")
        rate = data["rates"]["USD"]
        return f"{amount} GHS = {amount * rate:.2f} USD"
'''


@pytest.fixture
def cfg(tmp_path):
    return {"self_extend": {"enabled": True, "dir": str(tmp_path / "skills")}}


@pytest.fixture
def ctx(memory, embedder, cfg):
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory), embedder)
    c = SkillContext(config=cfg, memory=memory, registry=reg)
    yield c
    LOAD_PROBLEMS.clear()


def errors(src):
    return " | ".join(validate_skill_source(src)["errors"])


# ---------- the checks: bugs found before anyone is asked ----------
def test_good_code_and_kit_code_pass():
    assert validate_skill_source(GOOD)["ok"]
    assert validate_skill_source(KIT_SKILL)["ok"]


def test_a_parameter_run_doesnt_take_is_caught():
    src = skill('        return "hi"', sig="name: str")
    e = errors(src)
    assert "`parameters` lists 'who' but run() has no argument called who" in e
    assert "run() needs 'name'" in e


def test_an_argument_without_default_must_be_required():
    src = skill('        return who', params='{"type": "object", "properties": {"who": {"type": "string"}}}')
    assert "has no default but isn't in `required`" in errors(src)
    ok = skill('        return who', params='{"type": "object", "properties": {"who": {"type": "string"}}}',
               sig='who: str = "there"')
    assert validate_skill_source(ok)["ok"]


def test_required_but_not_a_property_is_caught():
    src = skill('        return "hi"', params='{"type": "object", "properties": {}, "required": ["who"]}', sig="**kw")
    assert "'who' is in `required` but not in `properties`" in errors(src)


def test_a_forgotten_import_is_caught_with_its_line():
    src = skill('        data = json.loads(who)\n        return str(data)')
    assert "json (line 10)" in errors(src) and "never defined or imported" in errors(src)


def test_a_hard_coded_key_is_refused_without_repeating_it():
    key = "a8f9c2d7e1b04f6a9c3e5d7f1a2b4c6d"
    src = skill('        return who', extra=f'    API_KEY = "{key}"')
    e = errors(src)
    assert "looks like a real key" in e and "kit.key(" in e and key not in e
    groq = skill('        return who', extra='    token = "gsk_' + "A" * 40 + '"')
    assert "looks like a real GROQ_API_KEY" in errors(groq)


@pytest.mark.parametrize("body, says", [
    ('        import urllib.request\n        return urllib.request.urlopen("https://x.y").read().decode()',
     "urlopen() without a timeout"),
    ('        import httpx\n        return httpx.get("https://x.y", timeout=None).text', "timeout=None"),
    ('        answer = input("name? ")\n        return answer', "input() waits for a keyboard"),
])
def test_calls_that_can_hang_are_caught(body, says):
    assert says in errors(skill(body))


def test_work_at_startup_is_caught():
    net = skill('        return who', head=HEAD + 'import httpx\nRATES = httpx.get("https://x.y").json()\n')
    assert "runs as soon as Tony starts" in errors(net)
    env = skill('        return KEY', head=HEAD + 'import os\nKEY = os.environ.get("X_API_KEY")\n')
    assert "reads a key when Tony starts" in errors(env)
    fine = skill('        return PAT.sub("", who)', head=HEAD + 'import re\nPAT = re.compile(r"\\\\d")\nT = {}\nT.update(a=1)\n')
    assert validate_skill_source(fine)["ok"]                 # ordinary set-up isn't flagged


def test_run_must_return_its_result():
    assert "never returns its result" in errors(skill('        print(who)'))
    assert "generator" in errors(skill('        yield who'))
    asyn = GOOD.replace("    def run(", "    async def run(")
    assert "not `async def`" in errors(asyn)


def test_a_skill_that_deletes_without_asking_is_pointed_out():
    src = skill('        import os\n        os.remove(who)\n        return "gone"')
    r = validate_skill_source(src)
    assert r["ok"] and "it won't ask you before each run (risky isn't set)" in r["warnings"]
    asks = skill('        import os\n        os.remove(who)\n        return "gone"', extra="    risky = True")
    assert not any("won't ask" in w for w in validate_skill_source(asks)["warnings"])


# ---------- checks run BEFORE the user is asked ----------
def agent_for(memory, embedder, cfg, replies, router=None):
    c = SkillContext(config=cfg, memory=memory)
    reg = SkillRegistry.discover(c, embedder)
    c.registry = reg
    llm = ScriptedLLM(replies, label="groq/gpt-oss-120b")
    approvals = []
    agent = Agent(router or Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]}), reg, memory,
                  confirm=lambda desc: approvals.append(desc) or True, top_k_skills=30, learn=False)
    return agent, reg, llm, approvals


def test_the_user_only_sees_code_that_passes(memory, embedder, cfg):
    broken = skill('        return f"Hello, {who}!" + json.dumps(1)')
    agent, reg, llm, approvals = agent_for(memory, embedder, cfg, [
        call("create_skill", json.dumps({"name": "greet", "code": broken})),
        call("create_skill", json.dumps({"name": "greet", "code": GOOD}), id="c2"),
        "Done."])
    assert agent.run("build yourself a skill to greet people") == "Done."
    assert len(approvals) == 1 and "json.dumps" not in approvals[0]      # never asked about the broken one
    first = [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"][-1]["content"]
    assert "json (line" in first and "the user hasn't been asked yet" in first
    assert reg.get("greet").run(who="Ama") == "Hello, Ama!"


def test_no_skill_writing_on_the_small_laptop_model(memory, embedder, cfg, ctx):
    cloud = ScriptedLLM([], label="groq/gpt-oss-120b")
    local = ScriptedLLM([], label="ollama/qwen2.5:3b-instruct")
    router = Router({"chat": [cloud, local]})
    st = router._st(cloud)
    st.cooldown_until, st.reason = router.clock() + 600, "rate limited"
    ctx.router = router
    why = CreateSkill(ctx).precheck({"name": "greet", "code": GOOD})
    assert why and "small laptop model" in why
    router.mode = "offline"                                   # the user chose offline: their call
    assert CreateSkill(ctx).precheck({"name": "greet", "code": GOOD}) is None


# ---------- tried once before it's called installed ----------
def test_a_working_skill_is_tried_and_reported(ctx, cfg, tmp_path):
    out = CreateSkill(ctx).run(name="greet", code=GOOD, test_args={"who": "Kofi"})
    assert "Installed new skill 'greet'" in out and "Tried it with {\"who\": \"Kofi\"} and it worked: Hello, Kofi!" in out
    assert ctx.registry.get("greet") is not None


def test_a_crash_on_trying_undoes_the_install_and_names_the_line(ctx, tmp_path):
    crashes = skill('        table = {}\n        return table[who]')
    with pytest.raises(SkillError) as e:
        CreateSkill(ctx).run(name="greet", code=crashes, test_args={"who": "Kofi"})
    msg = str(e.value)
    assert "crashed: KeyError" in msg and "line 11 of the skill: return table[who]" in msg
    assert "Nothing was installed" in msg
    assert ctx.registry.get("greet") is None and not (tmp_path / "skills" / "greet.py").exists()


def test_a_skill_reporting_its_own_problem_is_still_installed(ctx):
    needs_key = skill('        import os\n        if not os.environ.get("EXAMPLE_API_KEY"):\n'
                      '            raise SkillError("needs EXAMPLE_API_KEY: run jarvis secret EXAMPLE_API_KEY")\n'
                      '        return who')
    out = CreateSkill(ctx).run(name="greet", code=needs_key, test_args={"who": "Kofi"})
    assert "stopped with its own message: needs EXAMPLE_API_KEY" in out and ctx.registry.get("greet")


def test_risky_skills_and_bad_test_args_arent_tried(ctx):
    risky = skill('        return "sent"', extra="    risky = True")
    assert "Not tried: it's marked risky" in CreateSkill(ctx).run(name="greet", code=risky, test_args={"who": "A"})
    ctx.registry.remove("greet")
    os.remove(os.path.join(ctx.config["self_extend"]["dir"], "greet.py"))
    out = CreateSkill(ctx).run(name="greet", code=GOOD, test_args={"who": 5})
    assert "Not tried: test_args don't fit" in out and ctx.registry.get("greet")


def test_a_slow_skill_is_installed_with_a_note(ctx, monkeypatch):
    monkeypatch.setattr(meta, "TRY_SECONDS", 0.2)
    slow = skill('        import time\n        time.sleep(1.5)\n        return who')
    out = CreateSkill(ctx).run(name="greet", code=slow, test_args={"who": "A"})
    assert "still working after 0.2 seconds" in out and ctx.registry.get("greet")


# ---------- replace: change in place, one approval, old version kept ----------
def test_replace_changes_it_in_place_and_keeps_the_old_version(ctx, tmp_path):
    CreateSkill(ctx).run(name="greet", code=GOOD)
    louder = GOOD.replace('f"Hello, {who}!"', 'f"HELLO, {who.upper()}!"')
    desc = CreateSkill(ctx).describe_call({"name": "greet", "code": louder, "replace": True})
    assert desc.startswith("CHANGE your self-written skill 'greet'")
    assert '-        return f"Hello, {who}!"' in desc and '+        return f"HELLO, {who.upper()}!"' in desc
    out = CreateSkill(ctx).run(name="greet", code=louder, replace=True, test_args={"who": "ama"})
    assert out.startswith("Updated your skill 'greet'") and "HELLO, AMA!" in out
    assert ctx.registry.get("greet").run(who="yaw") == "HELLO, YAW!"
    kept = list((tmp_path / "skills" / "_history").glob("greet-*.py"))
    assert len(kept) == 1 and 'f"Hello, {who}!"' in kept[0].read_text()
    assert load_custom_skills(SkillContext(config=ctx.config))[0].run(who="x") == "HELLO, X!"   # and after a restart


def test_a_replacement_that_crashes_puts_the_old_one_back(ctx, tmp_path):
    CreateSkill(ctx).run(name="greet", code=GOOD)
    broken = skill('        return {}[who]')
    with pytest.raises(SkillError, match="previous version is still in place"):
        CreateSkill(ctx).run(name="greet", code=broken, replace=True, test_args={"who": "a"})
    assert ctx.registry.get("greet").run(who="Esi") == "Hello, Esi!"
    assert 'f"Hello, {who}!"' in (tmp_path / "skills" / "greet.py").read_text()


def test_replace_rules(ctx):
    CreateSkill(ctx).run(name="greet", code=GOOD)
    assert "call create_skill again with replace=true" in CreateSkill(ctx).precheck({"name": "greet", "code": GOOD})
    calc = ctx.registry.get("calculate") or next(iter(ctx.registry.skills.values()))
    builtin_src = GOOD.replace('name = "greet"', f'name = "{calc.name}"')
    assert "built-in skills, which I can't replace" in CreateSkill(ctx).precheck(
        {"name": calc.name, "code": builtin_src, "replace": True})
    other = GOOD.replace('name = "greet"', 'name = "wave"')
    assert "no self-written skill called 'wave' to replace" in CreateSkill(ctx).precheck(
        {"name": "wave", "code": other, "replace": True})


def test_removing_keeps_a_copy_and_history_is_capped(ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(meta, "KEEP_VERSIONS", 2)
    CreateSkill(ctx).run(name="greet", code=GOOD)
    for i in range(3):
        CreateSkill(ctx).run(name="greet", code=GOOD.replace("Hello", f"Hi{i}"), replace=True)
    hist = tmp_path / "skills" / "_history"
    assert len(list(hist.glob("greet-*.py"))) == 2
    out = RemoveCustomSkill(ctx).run(name="greet")
    assert "A copy of its code is kept in" in out and not (tmp_path / "skills" / "greet.py").exists()
    assert any("Hi2" in f.read_text() for f in hist.glob("greet-*.py"))


# ---------- start-up: never silently missing ----------
def test_a_skill_that_fails_to_load_is_reported(ctx, cfg, tmp_path, monkeypatch):
    d = tmp_path / "skills"
    d.mkdir()
    (d / "greet.py").write_text(GOOD)
    (d / "broken.py").write_text(HEAD + "from jarvis.no_such_module import thing\n" + GOOD.replace(HEAD, "").replace(
        '"greet"', '"broken"'))
    loaded = load_custom_skills(SkillContext(config=cfg, memory=ctx.memory, registry=ctx.registry))
    assert [s.name for s in loaded] == ["greet"]
    assert "ModuleNotFoundError" in LOAD_PROBLEMS["broken"] and "line 4 of the skill" in LOAD_PROBLEMS["broken"]
    ctx.registry.add(loaded)
    listing = ListCustomSkills(ctx).run()
    assert "broken  ⚠ NOT WORKING: didn't load when I started" in listing and "replace=true" in listing

    class App:
        pass
    app = App()
    app.cfg = cfg
    status, area, text = selfcheck._my_skills(app)[0]
    assert status == "WARN" and area == "My own skills" and "1 of 2 need fixing: broken" in text


def test_a_built_in_with_the_same_name_wins(ctx, cfg, tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    taken = next(iter(ctx.registry.skills))
    (d / "stand_in.py").write_text(GOOD.replace('name = "greet"', f'name = "{taken}"'))
    assert load_custom_skills(SkillContext(config=cfg, registry=ctx.registry)) == []
    assert f"one of my built-in skills is now called '{taken}'" in LOAD_PROBLEMS["stand_in"]


def test_fixing_a_broken_one_clears_the_warning(ctx, cfg, tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    (d / "greet.py").write_text(GOOD.replace('return f"Hello, {who}!"', "return undefined_name"))
    load_custom_skills(SkillContext(config=cfg, registry=ctx.registry))
    LOAD_PROBLEMS["greet"] = "NameError"                     # (it imports fine; pretend start-up failed)
    CreateSkill(ctx).run(name="greet", code=GOOD, replace=True)
    assert "greet" not in LOAD_PROBLEMS and ctx.registry.get("greet").run(who="A") == "Hello, A!"


# ---------- in a turn ----------
def test_test_args_come_as_json_text_from_the_model(memory, embedder, cfg):
    agent, reg, llm, approvals = agent_for(memory, embedder, cfg, [
        call("create_skill", json.dumps({"name": "greet", "code": GOOD, "test_args": '{"who": "Efua"}'})), "Done."])
    agent.run("build yourself a skill to greet people")
    result = [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"][-1]["content"]
    assert "and it worked: Hello, Efua!" in result
    agent2, reg2, llm2, _ = agent_for(memory, embedder, {"self_extend": {"enabled": True, "dir": cfg["self_extend"]["dir"]
                                                            + "2"}}, [
        call("create_skill", json.dumps({"name": "greet", "code": GOOD, "test_args": {"who": "Esi"}})), "Done."])
    agent2.run("build yourself a skill to greet people")
    result = [m for m in llm2.calls[1]["messages"] if m.get("role") == "tool"][-1]["content"]
    assert "and it worked: Hello, Esi!" in result             # sent as an object anyway: still fine
    schema = reg.get("create_skill").parameters["properties"]
    assert all(p.get("type") != "object" for p in schema.values())   # (Gemini refuses an object with no properties)


def test_a_new_skill_can_be_used_in_the_same_turn(memory, embedder, cfg):
    agent, reg, llm, approvals = agent_for(memory, embedder, cfg, [
        call("create_skill", json.dumps({"name": "greet", "code": GOOD})),
        call("greet", json.dumps({"who": "Akua"}), id="c2"),
        "Hello, Akua!"])
    assert agent.run("build yourself a skill to greet people, then greet Akua") == "Hello, Akua!"
    offered = [t["function"]["name"] for t in llm.calls[1]["tools"]]
    assert "greet" in offered
    result = [m for m in llm.calls[2]["messages"] if m.get("role") == "tool"][-1]["content"]
    assert result == "Hello, Akua!"


def write_skill(cfg, code, name="greet"):
    d = custom_mod.custom_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.py").write_text(code)


def turn_with(memory, embedder, cfg, code, args):
    write_skill(cfg, code)
    c = SkillContext(config=cfg, memory=memory)
    reg = SkillRegistry.discover(c, embedder)
    c.registry = reg
    reg.add(load_custom_skills(c))
    llm = ScriptedLLM([call("greet", json.dumps(args)), "ok"], label="groq/gpt-oss-120b")
    agent = Agent(Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]}), reg, memory,
                  confirm=lambda d: True, top_k_skills=30, learn=False)
    agent.run("greet Abena")
    return reg, [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"][-1]["content"]


def test_a_runtime_crash_names_the_line_and_offers_a_fix(memory, embedder, cfg):
    reg, result = turn_with(memory, embedder, cfg, skill('        table = {}\n        return table[who]'),
                            {"who": "Abena"})
    assert "KeyError" in result and "line 11 of the skill: return table[who]" in result
    assert "offer to fix it (create_skill with the same name and replace=true)" in result
    assert reg.get("greet") is not None                      # a data bug: not taken away


def test_a_skill_called_wrong_is_disabled(memory, embedder, cfg):
    wrong = skill('        return "hi"', sig="")                # (written straight to disk: never checked)
    reg, result = turn_with(memory, embedder, cfg, wrong, {"who": "Abena"})
    assert "is broken (TypeError" in result and "I've disabled it" in result
    assert reg.get("greet") is None


def test_a_wrong_call_inside_the_skill_isnt_mistaken_for_that(memory, embedder, cfg):
    inner = skill('        def run(x):\n            return x\n        return run(who, 2)')
    reg, result = turn_with(memory, embedder, cfg, inner, {"who": "Abena"})
    assert "TypeError" in result and "I've disabled it" not in result and reg.get("greet") is not None


# ---------- kit ----------
class Answers:
    """httpx.request stand-in: hands out the queued answers (a status, or an exception) in order."""
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, method, url, **kw):
        self.calls.append((method, url, kw))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        status, body = a
        req = httpx.Request(method, url)
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body, request=req)
        return httpx.Response(status, text=body, request=req)


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(kit, "_sleep", lambda s: None)


def test_kit_get_json_retries_a_busy_service(monkeypatch, no_wait):
    fake = Answers((503, "busy"), (200, {"rates": {"USD": 0.08}}))
    monkeypatch.setattr(httpx, "request", fake)
    assert kit.get_json("https://open.er-api.com/v6/latest/GHS") == {"rates": {"USD": 0.08}}
    assert len(fake.calls) == 2 and fake.calls[0][2]["timeout"] == kit.TIMEOUT
    assert fake.calls[0][2]["headers"]["User-Agent"].startswith("Tony/")


@pytest.mark.parametrize("answer, says", [
    ((401, "bad key"), "answered 401 (the key or sign-in was refused"),
    ((404, ""), "answered 404 (that address or item doesn't exist)"),
    ((200, "<html>not json</html>"), "didn't send JSON"),
    (httpx.ConnectTimeout("slow"), "didn't answer within 20 seconds"),
])
def test_kit_errors_are_plain_words(monkeypatch, no_wait, answer, says):
    monkeypatch.setattr(httpx, "request", Answers(*([answer] * 3)))
    with pytest.raises(SkillError, match=r".*") as e:
        kit.get_json("https://api.example.com/x")
    assert says in str(e.value) and "api.example.com" in str(e.value)


def test_kit_post_isnt_repeated_by_default(monkeypatch, no_wait):
    fake = Answers((503, "busy"), (200, {"ok": True}))
    monkeypatch.setattr(httpx, "request", fake)
    with pytest.raises(SkillError, match="503"):
        kit.post_json("https://api.example.com/send", {"to": "x"})
    assert len(fake.calls) == 1                              # it may have gone through: never sent twice


def test_kit_key_from_settings_then_asked_privately_then_explained(monkeypatch):
    from jarvis import channels, config
    monkeypatch.setenv("EXAMPLE_API_KEY", "abc123")
    assert kit.key("EXAMPLE_API_KEY") == "abc123"
    monkeypatch.delenv("EXAMPLE_API_KEY")
    saved = {}
    monkeypatch.setattr(config, "set_env_value", lambda n, v: saved.update({n: v}))
    monkeypatch.setattr(channels, "ask_secret", lambda q, seconds=300: "  xyz789  ")
    assert kit.key("EXAMPLE_API_KEY", "the rates service") == "xyz789"
    assert saved == {"EXAMPLE_API_KEY": "xyz789"} and os.environ["EXAMPLE_API_KEY"] == "xyz789"
    monkeypatch.delenv("EXAMPLE_API_KEY")
    monkeypatch.setattr(channels, "ask_secret", lambda q, seconds=300: None)
    with pytest.raises(SkillError, match=r"jarvis secret EXAMPLE_API_KEY"):
        kit.key("EXAMPLE_API_KEY")
    with pytest.raises(SkillError, match="capitals"):
        kit.key("bad name")


def test_kit_saves_data_per_skill(ctx):
    sk = CreateSkill(ctx)
    assert kit.load(sk, default=[]) == []
    kit.save(sk, ["a", {"n": 1}])
    assert kit.load(sk) == ["a", {"n": 1}] and kit.load("other_skill", default="none", memory=ctx.memory) == "none"
    with pytest.raises(SkillError, match="can't save that"):
        kit.save(sk, {1, 2})


def test_a_kit_skill_installs_and_runs(ctx, monkeypatch, no_wait):
    monkeypatch.setattr(httpx, "request", Answers((200, {"rates": {"USD": 0.08}})))
    out = CreateSkill(ctx).run(name="cedi_rate", code=KIT_SKILL, test_args={"amount": 100})
    assert "and it worked: 100 GHS = 8.00 USD" in out
