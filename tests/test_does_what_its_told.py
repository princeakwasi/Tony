"""Tony acts instead of saying "I can't" or "I'll do that" without doing it; config edge cases don't break tools."""
import pytest

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.agent import Agent
from jarvis.agent.loop import promises_without_doing, says_cant
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillError


@pytest.mark.parametrize("text", ["I'm sorry, but I can't open applications on your computer.",
                                  "As an AI, I don't have access to your files.",
                                  "I don't have the ability to set alarms.", "You'll need to do that manually."])
def test_refusals_recognised(text):
    assert says_cant(text)


@pytest.mark.parametrize("text", ["I can't find any file named cv.pdf in your folders.", "I can't wait to hear!",
                                  "I can't say for sure.", "Done: reminder set for 18:00.", "It's 24°C and sunny."])
def test_normal_replies_left_alone(text):
    assert not says_cant(text) and not promises_without_doing(text)


def test_empty_promises_recognised():
    assert promises_without_doing("Sure Sir, I'll set that reminder for 6pm.")
    assert promises_without_doing("Okay, let me open Notepad for you.")
    assert not promises_without_doing("Let me know if you need more.")


def _agent(memory, embedder, replies):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["open_app"].run = lambda **k: "Opened Notepad."
    return Agent.from_config({"agent": {"resume_hours": 0, "top_k_skills": 1}}, router, reg, memory,
                             lambda d: True, learn=False), llm


def test_refusal_is_retried_with_more_tools(memory, embedder):
    a, llm = _agent(memory, embedder, ["I'm sorry, I can't open programs on your computer.",
                                       call("open_app", '{"app": "notepad"}'), "Opened Notepad."])
    assert a.run("open notepad please") == "Opened Notepad."
    note = llm.calls[1]["messages"][-1]["content"]
    assert "System note" in note and "create_skill" in note
    assert "(new: " in note                       # more tools were added for the retry


def test_empty_promise_is_retried(memory, embedder):
    a, llm = _agent(memory, embedder, ["Sure, I'll open Notepad now.", call("open_app", '{"app": "notepad"}'), "Done."])
    assert a.run("open notepad") == "Done."
    assert "called no tool" in llm.calls[1]["messages"][-1]["content"]


def test_retry_happens_once_and_not_after_tool_use(memory, embedder):
    a, llm = _agent(memory, embedder, ["I can't do that.", "I can't do that."])
    a.run("open notepad")
    assert len(llm.calls) == 2
    a, llm = _agent(memory, embedder, [call("open_app", '{"app": "x"}'), "I can't open x: it isn't installed."])
    a.run("open x")
    assert len(llm.calls) == 2      # a refusal after a tool ran reports a real result: left alone


def test_bare_tilde_in_config_means_home(tmp_path, monkeypatch):
    from jarvis.config import expand
    from jarvis.skills.files import ReadFile
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert expand(None) == tmp_path.resolve()
    (tmp_path / "n.txt").write_text("hi")
    ctx = SkillContext(config={"files": {"allowed_dirs": ["~/Documents", None], "blocked_dirs": None}}, memory=None, router=None)
    assert ReadFile(ctx).run(path=str(tmp_path / "n.txt")) == "hi"


def test_shipped_config_has_no_bare_tilde():
    import yaml
    from pathlib import Path
    cfg = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
    assert None not in cfg["files"]["allowed_dirs"]


def test_create_folder_over_a_file_is_a_clear_error(tmp_path):
    from jarvis.skills.file_ops import CreateFolder
    (tmp_path / "x").write_text("file")
    ctx = SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}}, memory=None, router=None)
    with pytest.raises(SkillError, match="already a FILE"):
        CreateFolder(ctx).run(path=str(tmp_path / "x"))


def test_calendar_not_signed_in_is_a_clear_error(monkeypatch):
    from jarvis.integrations import gcal, google_auth

    def nope(cfg):
        raise google_auth.GoogleAuthError("not signed in to Google")
    monkeypatch.setattr(google_auth, "from_config", nope)
    with pytest.raises(gcal.CalendarError, match="jarvis google-auth"):
        gcal._headers({})
