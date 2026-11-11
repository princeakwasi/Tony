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
    code, out = _run(http, ["123", "y"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 0 and "share to the Page 'Story Hub'" in out
    assert "FACEBOOK_PAGE_TOKEN=PAGE_TOKEN" in (tmp_path / "env").read_text()
    assert load_config()["blog"]["facebook_page_id"] == "555"
    exchange = next(p for u, p in http.calls if u == EXCHANGE)
    accounts = next(p for u, p in http.calls if u == ACCOUNTS)
    assert exchange["fb_exchange_token"] == "SHORT" and exchange["client_id"] == "123" and accounts["access_token"] == "LONG"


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


APP = "https://graph.facebook.com/v27.0/app"


def test_app_id_is_taken_from_the_token_when_typed_wrong(monkeypatch, tmp_path):
    http = FakeHTTP({APP: (200, {"id": "1234567890", "name": "Tony"}), EXCHANGE: (200, {"access_token": "LONG"}),
                     ACCOUNTS: (200, {"data": [{"id": "555", "name": "Story Hub", "access_token": "PAGE_TOKEN"}]})})
    code, out = _run(http, ["abc-secret-pasted-here", "y"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 0 and "isn't the app this token belongs to" in out
    assert http.calls[1][1]["client_id"] == "1234567890"
    http2 = FakeHTTP({APP: (200, {"id": "1234567890", "name": "Tony"}), EXCHANGE: (200, {"access_token": "LONG"}),
                      ACCOUNTS: (200, {"data": [{"id": "555", "name": "Story Hub", "access_token": "PAGE_TOKEN"}]})})
    code, out = _run(http2, ["", "y"], ["secret", "SHORT"], monkeypatch, tmp_path)     # Enter = work it out
    assert code == 0 and http2.calls[1][1]["client_id"] == "1234567890"


def test_a_non_number_app_id_is_explained(monkeypatch, tmp_path):
    http = FakeHTTP({APP: (400, {"error": {"message": "x"}})})
    code, out = _run(http, ["my page"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 1 and "isn't an App ID" in out and not (tmp_path / "env").exists()


def test_wrong_secret_says_which_field(monkeypatch, tmp_path):
    http = FakeHTTP({APP: (200, {"id": "123", "name": "Tony"}),
                     EXCHANGE: (400, {"error": {"message": "Error validating client secret."}})})
    code, out = _run(http, ["123"], ["bad", "SHORT"], monkeypatch, tmp_path)
    assert code == 1 and "App Secret doesn't match" in out


def test_the_only_page_must_be_confirmed_and_can_be_disconnected(monkeypatch, tmp_path):
    http = FakeHTTP({EXCHANGE: (200, {"access_token": "LONG"}),
                     ACCOUNTS: (200, {"data": [{"id": "9", "name": "PCG Congregation", "access_token": "CHURCH"}]})})
    code, out = _run(http, ["123", "n"], ["secret", "SHORT"], monkeypatch, tmp_path)
    assert code == 1 and "Not linked" in out and not (tmp_path / "env").exists()
    (tmp_path / "env").write_text("GROQ_API_KEY=g\nFACEBOOK_PAGE_TOKEN=CHURCH\n")
    said = []
    assert fb.disconnect(say=said.append) == 0
    assert (tmp_path / "env").read_text() == "GROQ_API_KEY=g\n" and "Disconnected" in said[0]
    assert load_config()["blog"]["facebook_share"] == "personal" and load_config()["blog"]["facebook_page_id"] == ""
