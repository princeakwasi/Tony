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
