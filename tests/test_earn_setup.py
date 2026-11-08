import json
import time
from types import SimpleNamespace

import yaml

from jarvis.config import load_config, set_user_setting, user_config_path
from jarvis.integrations import earn_check


# ---------- personal settings ----------
def test_set_user_setting_layers_over_defaults():
    set_user_setting("blog.blogger_blog_id", "1234567890123456789")
    set_user_setting("blog.region", "ghana")
    set_user_setting("user.location", "Kumasi")
    cfg = load_config()
    assert cfg["blog"]["blogger_blog_id"] == "1234567890123456789"  # ids stay strings
    assert cfg["blog"]["region"] == "ghana" and cfg["user"]["location"] == "Kumasi"
    assert cfg["blog"]["min_originality"] == 97  # untouched defaults survive the merge
    assert cfg["roles"]["chat"]  # unrelated sections untouched


def test_set_user_setting_parses_numbers_and_bools():
    assert set_user_setting("blog.drafts_per_day", "2") == 2
    assert set_user_setting("voice.speak", "true") is True
    saved = yaml.safe_load(user_config_path().read_text())
    assert saved["blog"]["drafts_per_day"] == 2 and saved["voice"]["speak"] is True


def test_set_user_setting_rejects_bad_names():
    import pytest
    with pytest.raises(ValueError):
        set_user_setting("blog/../../x", "1")


def test_explicit_config_path_ignores_personal_settings(tmp_path):
    set_user_setting("user.location", "Kumasi")
    p = tmp_path / "c.yaml"
    p.write_text("user: {location: Accra}\n")
    assert load_config(str(p))["user"]["location"] == "Accra"


def test_set_command(capsys):
    from jarvis.cli import main
    assert main(["set", "blog.blogger_blog_id", "42"]) == 0
    assert "Saved" in capsys.readouterr().out
    assert load_config()["blog"]["blogger_blog_id"] == "42"


# ---------- earning checks (fake HTTP; read-only) ----------
class FakeHTTP:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        for prefix, (code, body) in self.routes.items():
            if url.startswith(prefix):
                return SimpleNamespace(status_code=code, json=lambda b=body: b, text=json.dumps(body))
        raise AssertionError(f"unexpected GET {url}")


def _google_files(tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "cs"}}))
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"access_token": "at", "expires_at": time.time() + 3600, "refresh_token": "rt"}))
    return {"google": {"client_secret": str(secret), "token": str(token)}}


def _statuses(checks):
    return [(s, label) for s, label, _ in checks]


def test_nothing_set_up_gives_clear_next_steps(tmp_path, monkeypatch):
    for k in ("FACEBOOK_PAGE_TOKEN", "X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
        monkeypatch.delenv(k, raising=False)
    cfg = {"google": {"client_secret": str(tmp_path / "none.json"), "token": str(tmp_path / "none2.json")}}
    checks = earn_check.earning_checks(cfg, FakeHTTP({}))
    assert _statuses(checks) == [("TODO", "google"), ("TODO", "facebook"), ("TODO", "x")]


def test_signed_in_lists_blogs_and_suggests_set_command(tmp_path, monkeypatch):
    monkeypatch.delenv("FACEBOOK_PAGE_TOKEN", raising=False)
    cfg = _google_files(tmp_path)
    http = FakeHTTP({
        "https://www.googleapis.com/blogger/v3/users/self/blogs": (200, {"items": [
            {"id": "777", "name": "Akwasi News", "url": "https://akwasinews.blogspot.com/"}]}),
        "https://adsense.googleapis.com/v2/accounts": (200, {"accounts": []}),
    })
    checks = earn_check.earning_checks(cfg, http)
    text = "\n".join(d for _, _, d in checks)
    assert "Akwasi News  id 777" in text
    assert "jarvis set blog.blogger_blog_id 777" in text
    assert ("TODO", "adsense") in _statuses(checks)


def test_configured_blog_is_confirmed(tmp_path):
    cfg = _google_files(tmp_path) | {"blog": {"blogger_blog_id": "777"}}
    http = FakeHTTP({
        "https://www.googleapis.com/blogger/v3/users/self/blogs": (200, {"items": [{"id": "777", "name": "Akwasi News"}]}),
        "https://adsense.googleapis.com/v2/accounts": (200, {"accounts": [{"name": "accounts/pub-1", "state": "READY"}]}),
    })
    checks = earn_check.earning_checks(cfg, http)
    assert ("OK", "blogger") in _statuses(checks) and ("OK", "adsense") in _statuses(checks)


def test_blogger_api_disabled_explains_fix(tmp_path):
    cfg = _google_files(tmp_path)
    http = FakeHTTP({"https://www.googleapis.com/blogger/v3/users/self/blogs": (403, {"error": "disabled"}),
                     "https://adsense.googleapis.com/v2/accounts": (403, {})})
    checks = earn_check.earning_checks(cfg, http)
    assert any(s == "FAIL" and "Blogger API v3" in d for s, _, d in checks)


def test_facebook_token_without_page_id_suggests_it(monkeypatch):
    monkeypatch.setenv("FACEBOOK_PAGE_TOKEN", "tok")
    http = FakeHTTP({"https://graph.facebook.com/v21.0/me": (200, {"id": "555", "name": "Akwasi News Page"})})
    (status, _, detail), = earn_check.facebook_checks({"blog": {}}, http)
    assert status == "TODO" and "jarvis set blog.facebook_page_id 555" in detail


def test_x_keys_checked_read_only(monkeypatch):
    for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
        monkeypatch.setenv(k, "v")
    http = FakeHTTP({earn_check.X_ME_URL: (200, {"data": {"username": "akwasi"}})})
    assert earn_check.x_checks(http) == [("OK", "x", "will post as @akwasi")]
    monkeypatch.delenv("X_ACCESS_SECRET")
    assert earn_check.x_checks(http)[0][0] == "FAIL"
