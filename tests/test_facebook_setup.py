import json
import os
from types import SimpleNamespace

import pytest

from jarvis.config import load_config, set_env_value
from jarvis.integrations import facebook_setup as fb


def test_set_env_value_replaces_and_keeps_other_keys(tmp_path, monkeypatch):
    env = tmp_path / "env"
    env.write_text("GROQ_API_KEY=gsk_1\nFACEBOOK_PAGE_TOKEN=old\nOPENROUTER_API_KEY=sk-or-2\n", encoding="utf-8")
    monkeypatch.delenv("FACEBOOK_PAGE_TOKEN", raising=False)
    set_env_value("FACEBOOK_PAGE_TOKEN", "new", env)
    assert env.read_text().splitlines() == ["GROQ_API_KEY=gsk_1", "FACEBOOK_PAGE_TOKEN=new", "OPENROUTER_API_KEY=sk-or-2"]
    set_env_value("X_API_KEY", "k", env)
    assert env.read_text().splitlines()[-1] == "X_API_KEY=k"
    assert os.environ["FACEBOOK_PAGE_TOKEN"] == "new"
    with pytest.raises(ValueError):
        set_env_value("BAD NAME", "x", env)


class FakeHTTP:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, params=None, **kw):
        self.calls.append((url, params))
        for prefix, (code, body) in self.routes.items():
            if url.startswith(prefix):
                return SimpleNamespace(status_code=code, json=lambda b=body: b, text=json.dumps(body))
        raise AssertionError(url)


def _run(http, answers, secrets, monkeypatch, tmp_path):
    monkeypatch.setattr("jarvis.config.env_file_path", lambda: tmp_path / "env")
    said = []
    code = fb.run(ask=lambda p: answers.pop(0), ask_secret=lambda p: secrets.pop(0), say=said.append, http=http)
    return code, "\n".join(said)


EXCHANGE = "https://graph.facebook.com/v27.0/oauth/access_token"
ACCOUNTS = "https://graph.facebook.com/v27.0/me/accounts"


def test_single_page_is_saved(monkeypatch, tmp_path):
    http = FakeHTTP({EXCHANGE: (200, {"access_token": "LONG"}),
                     ACCOUNTS: (200, {"data": [{"id": "555", "name": "Story Hub", "access_token": "PAGE_TOKEN",
                                                "tasks": ["CREATE_CONTENT", "MANAGE"]}]})})
    code, out = _run(http, ["123"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 0 and "share to the Page 'Story Hub'" in out
    assert "FACEBOOK_PAGE_TOKEN=PAGE_TOKEN" in (tmp_path / "env").read_text()
    assert load_config()["blog"]["facebook_page_id"] == "555"
    assert http.calls[0][1]["fb_exchange_token"] == "SHORT" and http.calls[1][1]["access_token"] == "LONG"


def test_choose_between_pages(monkeypatch, tmp_path):
    http = FakeHTTP({EXCHANGE: (200, {"access_token": "LONG"}),
                     ACCOUNTS: (200, {"data": [{"id": "1", "name": "Old Page", "access_token": "T1"},
                                               {"id": "2", "name": "Story Hub", "access_token": "T2"}]})})
    code, out = _run(http, ["123", "2"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 0 and "FACEBOOK_PAGE_TOKEN=T2" in (tmp_path / "env").read_text()


def test_refused_exchange_saves_nothing(monkeypatch, tmp_path):
    http = FakeHTTP({EXCHANGE: (400, {"error": {"message": "Invalid OAuth access token."}})})
    code, out = _run(http, ["123"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 1 and "Invalid OAuth access token" in out and not (tmp_path / "env").exists()


def test_secret_command_saves_hidden_value(monkeypatch, tmp_path, capsys):
    from jarvis.cli import main
    monkeypatch.setattr("jarvis.config.env_file_path", lambda: tmp_path / "env")
    monkeypatch.setattr("getpass.getpass", lambda prompt: "abcd efgh ijkl mnop")
    assert main(["secret", "JARVIS_EMAIL_PASSWORD"]) == 0
    assert "JARVIS_EMAIL_PASSWORD=abcd efgh ijkl mnop" in (tmp_path / "env").read_text()
    assert "abcd" not in capsys.readouterr().out  # never echoed
