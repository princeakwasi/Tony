from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import Skill, localize_skill


class Demo(Skill):
    name = "demo"
    description = "Teach Jarvis a thing. Jarvis will remember."
    keywords = "ask Jarvis demo"
    parameters = {"type": "object", "properties": {}}

    def run(self):
        return "ok"


def test_localize_replaces_token_in_description_and_keywords_and_schema():
    s = localize_skill(Demo(SkillContext()), "Tony")
    assert s.description == "Teach Tony a thing. Tony will remember."
    assert "Tony" in s.keywords and "Jarvis" not in s.keywords
    assert s.schema()["function"]["description"] == "Teach Tony a thing. Tony will remember."


def test_default_name_leaves_jarvis_untouched():
    s = localize_skill(Demo(SkillContext()), "Jarvis")
    assert s.description == "Teach Jarvis a thing. Jarvis will remember."


def test_registry_localizes_real_skills_from_config():
    tony = SkillRegistry.discover(SkillContext(config={"assistant": {"name": "Tony"}}))
    assert not any("Jarvis" in s.schema()["function"]["description"] for s in tony.skills.values())
    assert any("Tony" in s.schema()["function"]["description"] for s in tony.skills.values())
    plain = SkillRegistry.discover(SkillContext())
    assert any("Jarvis" in s.schema()["function"]["description"] for s in plain.skills.values())


def test_added_custom_skill_is_localized():
    reg = SkillRegistry.discover(SkillContext(config={"assistant": {"name": "Tony"}}))
    reg.add([Demo(SkillContext(config={"assistant": {"name": "Tony"}}))])
    assert reg.get("demo").schema()["function"]["description"] == "Teach Tony a thing. Tony will remember."
