import os

import pytest

from jarvis.config import load_env_file

TOKEN = "7123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_x"


@pytest.mark.parametrize("line", [
    f"TELEGRAM_BOT_TOKEN={TOKEN}",
    f"TELEGRAM_BOT_TOKEN = {TOKEN}",
    f'TELEGRAM_BOT_TOKEN="{TOKEN}"',
    f"TELEGRAM_API_KEY={TOKEN}",
    f"telegram_token={TOKEN}",
    f"Telegram api key: {TOKEN}",
    f"TELEGRAM_BOT_TOKEN: {TOKEN}",
    TOKEN,                                  # only the token, nothing in front
    f"bot{TOKEN}",
])
def test_telegram_token_found_however_it_was_typed(tmp_path, monkeypatch, line):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    f = tmp_path / "env"
    f.write_text(f"GROQ_API_KEY=gsk_abc\r\n{line}\r\n", encoding="utf-8-sig")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    load_env_file(f)
    assert os.environ["TELEGRAM_BOT_TOKEN"] == TOKEN and os.environ["GROQ_API_KEY"] == "gsk_abc"


def test_env_txt_next_to_env_is_read_too(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for k in ("TELEGRAM_BOT_TOKEN", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    d = tmp_path / ".jarvis"
    d.mkdir()
    (d / "env").write_text("GROQ_API_KEY=gsk_abc\n")
    (d / "env.txt").write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-16")   # Notepad "Save as"
    load_env_file()
    assert os.environ["TELEGRAM_BOT_TOKEN"] == TOKEN and os.environ["GROQ_API_KEY"] == "gsk_abc"


def test_key_typed_where_the_name_goes_is_saved_under_the_right_name(tmp_path, monkeypatch, capsys):
    from jarvis import cli
    from jarvis.config import guess_key_name
    assert guess_key_name("gsk_" + "a" * 40) == "GROQ_API_KEY" and guess_key_name("sk-or-v1-" + "b" * 40) == "OPENROUTER_API_KEY"
    assert guess_key_name("AQ." + "c" * 40) == "GEMINI_API_KEY" and guess_key_name(TOKEN) == "TELEGRAM_BOT_TOKEN"
    assert guess_key_name("GEMINI_API_KEY") is None
    saved = {}
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: saved.setdefault(k, v) and "env")
    monkeypatch.setattr("jarvis.config.load_env_file", lambda *a, **k: [])
    assert cli.main(["secret", "AQ." + "c" * 40]) == 0 and saved == {"GEMINI_API_KEY": "AQ." + "c" * 40}
    assert cli.main(["secret", "not a name!"]) == 1 and "isn't a setting name" in capsys.readouterr().out


def test_a_pasted_command_is_not_saved_as_a_key(monkeypatch, capsys):
    from jarvis import cli
    from jarvis.config import not_a_key
    assert not_a_key(r".venv\Scripts\python.exe -m jarvis secret GEMINI_API_KEY")
    assert not_a_key("GEMINI_API_KEY") and not_a_key("https://aistudio.google.com/apikey")
    assert not_a_key("AQ." + "c" * 40) is None and not_a_key("gsk_" + "a" * 40) is None
    saved = {}
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: saved.setdefault(k, v) and "env")
    monkeypatch.setattr("jarvis.config.load_env_file", lambda *a, **k: [])
    monkeypatch.setattr("getpass.getpass", lambda p: r".venv\Scripts\python.exe -m jarvis secret GEMINI_API_KEY")
    assert cli.main(["secret", "GEMINI_API_KEY"]) == 1 and not saved
    assert "Not saved" in capsys.readouterr().out


def test_a_key_pasted_to_tony_is_saved_but_never_remembered_or_sent_to_a_model(memory, embedder, tmp_path, monkeypatch):
    from conftest import ScriptedLLM
    from jarvis import channels
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillContext, SkillRegistry
    saved = {}
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: saved.setdefault(k, v) and tmp_path / "env")
    llm = ScriptedLLM(["should not be called"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    agent = Agent(router, reg, memory, channels.confirm, learn=False)
    key = "csk-" + "a1b2c3d4" * 5
    out = agent.run(f"here is my cerebras key {key} please add it")
    assert saved == {"CEREBRAS_API_KEY": key} and "Saved your CEREBRAS_API_KEY" in out
    assert llm.calls == [] and agent.history == []
    everything = " ".join(m["content"] for m in memory.session_transcript(agent.session_id))
    assert key not in everything and "value not stored" in everything


def test_telegram_deletes_a_message_containing_a_key(tmp_path, monkeypatch):
    from jarvis.config import find_secret
    assert find_secret("my groq key is gsk_" + "x" * 40) == ("GROQ_API_KEY", "gsk_" + "x" * 40)
    assert find_secret("remind me to buy 12 eggs at 10:30") is None
    assert find_secret("call me on 0241234567") is None


def test_a_pasted_facebook_token_is_refused_and_never_stored(memory, embedder):
    from conftest import ScriptedLLM
    from jarvis import channels
    from jarvis.agent import Agent
    from jarvis.llm.router import Router
    from jarvis.skills import SkillContext, SkillRegistry
    llm = ScriptedLLM(["should not be called"])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'])]})
    agent = Agent(router, SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder), memory,
                  channels.confirm, learn=False)
    token = "EAAU9pnqcegEBSweTQvPyApqQdYYBQnKr1ZCeZABlnqjv7kCwtn50tqE06bL5tSIAaMJ44A"
    out = agent.run(f"here is my page token {token}")
    assert "jarvis facebook-setup" in out and llm.calls == []
    assert token not in " ".join(m["content"] for m in memory.session_transcript(agent.session_id))
