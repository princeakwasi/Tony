"""The morning self-check said "67 of 115 of my own skills didn't load": the skills folder (~/.jarvis/skills) held
copies of Tony's own built-in modules (jarvis/skills/*.py as it was before Dec 11). They can never load from there
(`from .base import ...` needs the package), so they were never skills: they're moved out of the way, kept, and no
longer reported as broken. Real self-written skills in the same folder load as before."""
from pathlib import Path

import pytest

from jarvis import selfcheck
from jarvis.skills import custom
from jarvis.skills.base import SkillContext
from jarvis.skills.custom import COPIES_DIR, LOAD_PROBLEMS, SET_ASIDE, copy_of_builtin, load_custom_skills

OWN = Path(custom.__file__).resolve().parent
GOOD = ('from jarvis.skills.base import Skill\n\n\nclass Greet(Skill):\n    name = "greet"\n'
        '    description = "Greet someone."\n    parameters = {"type": "object", "properties": {}}\n\n'
        '    def run(self) -> str:\n        return "Hello!"\n')
# a skill of the user's own that happens to share a file name with a built-in module
NOTES = GOOD.replace("Greet", "Jot").replace('"greet"', '"jot_down"').replace("Greet someone.", "Jot a line.")


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    for name in ("weather.py", "blog.py", "base.py", "honesty.py", "registry.py"):
        (d / name).write_text((OWN / name).read_text(encoding="utf-8"), encoding="utf-8")
    old = (OWN / "calculator.py").read_text(encoding="utf-8").splitlines()     # an older version: lines differ
    (d / "calculator.py").write_text("\n".join(old[: len(old) * 2 // 3]) + "\n# old\n", encoding="utf-8")
    (d / "greet.py").write_text(GOOD)
    (d / "notes.py").write_text(NOTES)
    return d


def cfg_for(d):
    return {"self_extend": {"enabled": True, "dir": str(d)}}


def test_copies_of_built_in_modules_are_moved_aside_not_reported(folder):
    loaded = load_custom_skills(SkillContext(config=cfg_for(folder)))
    assert sorted(s.name for s in loaded) == ["greet", "jot_down"]
    assert LOAD_PROBLEMS == {}
    assert sorted(SET_ASIDE) == ["base.py", "blog.py", "calculator.py", "honesty.py", "registry.py", "weather.py"]
    kept = folder / COPIES_DIR
    assert (kept / "weather.py").read_text() == (OWN / "weather.py").read_text()       # kept, not deleted
    assert sorted(p.name for p in folder.glob("*.py")) == ["greet.py", "notes.py"]
    # and the next start finds nothing left to move
    load_custom_skills(SkillContext(config=cfg_for(folder)))
    assert SET_ASIDE == [] and LOAD_PROBLEMS == {}


def test_the_self_check_says_it_tidied_up_instead_of_67_broken_skills(folder):
    load_custom_skills(SkillContext(config=cfg_for(folder)))
    app = type("App", (), {"cfg": cfg_for(folder)})()
    status, area, text = selfcheck._my_skills(app)[0]
    assert status == "OK" and text.startswith("2 loaded") and "moved 6 stray copies" in text
    assert "didn't load" not in text


def test_a_self_written_skill_is_never_taken_for_a_copy(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "notes.py").write_text(NOTES)
    (d / "my_tool.py").write_text("from .base import Skill\n")     # broken, but its own: reported, not moved
    assert not copy_of_builtin(d / "notes.py") and not copy_of_builtin(d / "my_tool.py")
    load_custom_skills(SkillContext(config=cfg_for(d)))
    assert "my_tool" in LOAD_PROBLEMS and SET_ASIDE == [] and (d / "my_tool.py").is_file()


def test_a_skills_folder_pointing_at_tonys_own_code_is_refused_untouched():
    before = sorted(p.name for p in OWN.glob("*.py"))
    assert load_custom_skills(SkillContext(config=cfg_for(OWN))) == []
    assert "points at my own code" in LOAD_PROBLEMS["(skills folder)"] and SET_ASIDE == []
    assert sorted(p.name for p in OWN.glob("*.py")) == before and not (OWN / COPIES_DIR).exists()
    app = type("App", (), {"cfg": cfg_for(OWN)})()
    assert "set it back to ~/.jarvis/skills" in selfcheck._my_skills(app)[0][2]
