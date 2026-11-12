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
    assert _statuses(checks) == [("TODO", "google"), ("OK", "facebook"), ("TODO", "x")]   # own profile needs no setup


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


BLOGGER = "https://www.googleapis.com/blogger/v3"
FULL_SCOPE = {"scope": "https://www.googleapis.com/auth/blogger https://www.googleapis.com/auth/adsense.readonly"}


def _blog_routes(role="ADMIN", drafts=(200, {"items": []}), scope=FULL_SCOPE):
    return {  # most specific first: FakeHTTP matches by prefix
        "https://oauth2.googleapis.com/tokeninfo": (200, scope),
        f"{BLOGGER}/users/self/blogs/777": (200, {"blog_user_info": {"role": role, "hasAdminAccess": role == "ADMIN"}}),
        f"{BLOGGER}/users/self/blogs": (200, {"items": [{"id": "777", "name": "Akwasi News"}]}),
        f"{BLOGGER}/blogs/777/posts": drafts,
        "https://adsense.googleapis.com/v2/accounts": (200, {"accounts": [{"name": "accounts/pub-1", "state": "READY"}]}),
    }


def test_configured_blog_is_confirmed(tmp_path):
    cfg = _google_files(tmp_path) | {"blog": {"blogger_blog_id": "777"}}
    checks = earn_check.earning_checks(cfg, FakeHTTP(_blog_routes()))
    text = "\n".join(f"{s} {d}" for s, _, d in checks)
    assert "OK Blogger permission granted" in text and "OK your role on this blog: ADMIN" in text
    assert "OK can manage drafts" in text and ("OK", "adsense") in _statuses(checks)
    assert not any(s == "FAIL" for s, _, _ in checks)


def test_sign_in_without_blogger_write_permission(tmp_path):
    cfg = _google_files(tmp_path) | {"blog": {"blogger_blog_id": "777"}}
    readonly = {"scope": "https://www.googleapis.com/auth/adsense.readonly"}
    checks = earn_check.earning_checks(cfg, FakeHTTP(_blog_routes(scope=readonly)))
    assert any(s == "FAIL" and "lacks Blogger write permission" in d and "connect my Google account" in d for s, _, d in checks)


def test_reader_role_and_forbidden_drafts_are_explained(tmp_path):
    cfg = _google_files(tmp_path) | {"blog": {"blogger_blog_id": "777"}}
    denied = (403, {"error": {"message": "The caller does not have permission", "status": "PERMISSION_DENIED"}})
    checks = earn_check.earning_checks(cfg, FakeHTTP(_blog_routes(role="READER", drafts=denied)))
    text = "\n".join(f"{s} {d}" for s, _, d in checks)
    assert "FAIL your role on this blog: READER" in text and "Settings > Permissions" in text
    assert "FAIL can't manage drafts 403" in text and "The caller does not have permission" in text


def test_blogger_api_disabled_explains_fix(tmp_path):
    cfg = _google_files(tmp_path)
    http = FakeHTTP({"https://www.googleapis.com/blogger/v3/users/self/blogs": (403, {"error": "disabled"}),
                     "https://adsense.googleapis.com/v2/accounts": (403, {})})
    checks = earn_check.earning_checks(cfg, http)
    assert any(s == "FAIL" and "Blogger API v3" in d for s, _, d in checks)


def test_facebook_token_without_page_id_suggests_it(monkeypatch):
    monkeypatch.setenv("FACEBOOK_PAGE_TOKEN", "tok")
    http = FakeHTTP({"https://graph.facebook.com/v27.0/me": (200, {"id": "555", "name": "Akwasi News Page"})})
    (status, _, detail), = earn_check.facebook_checks({"blog": {"facebook_share": "page"}}, http)
    assert status == "TODO" and "jarvis set blog.facebook_page_id 555" in detail


def test_x_keys_checked_read_only(monkeypatch):
    for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
        monkeypatch.setenv(k, "v")
    http = FakeHTTP({earn_check.X_ME_URL: (200, {"data": {"username": "akwasi"}})})
    assert earn_check.x_checks(http) == [("OK", "x", "will post as @akwasi")]
    monkeypatch.delenv("X_ACCESS_SECRET")
    assert earn_check.x_checks(http)[0][0] == "FAIL"


def test_blog_test_command_reports_refusal_and_cleans_up_on_success(monkeypatch, tmp_path, capsys):
    import httpx
    from jarvis.cli import main
    from jarvis.skills import blog

    set_user_setting("blog.blogger_blog_id", "777")
    set_user_setting("google.client_secret", str(tmp_path / "s.json"))
    set_user_setting("google.token", str(tmp_path / "t.json"))
    _google_files(tmp_path)
    (tmp_path / "s.json").write_text((tmp_path / "secret.json").read_text())
    (tmp_path / "t.json").write_text((tmp_path / "token.json").read_text())

    def refuse(method, url, **kw):
        return httpx.Response(403, json={"error": {"message": "The caller does not have permission",
                                                   "details": [{"reason": "SOME_REASON"}]}}, request=httpx.Request(method, url))
    monkeypatch.setattr(blog.httpx, "request", refuse)
    assert main(["blog-test"]) == 1
    out = capsys.readouterr().out
    assert "Blogger refused" in out and "SOME_REASON" in out  # the full answer, details included

    calls = []

    def accept(method, url, **kw):
        calls.append(method)
        if method == "DELETE":
            return httpx.Response(204, request=httpx.Request(method, url))
        return httpx.Response(200, json={"id": "r9"}, request=httpx.Request(method, url))
    monkeypatch.setattr(blog.httpx, "request", accept)
    assert main(["blog-test"]) == 0
    assert calls == ["POST", "DELETE"] and "Saving drafts works" in capsys.readouterr().out


class FakeIMAP:
    def __init__(self, host, timeout=None, fail=False):
        self.fail = fail

    def login(self, user, pw):
        import imaplib
        if pw != "app-pass":
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")

    def select(self, box, readonly=False):
        return "OK", [b"3"]

    def search(self, charset, crit):
        return "OK", [b"4 7 9"]

    def logout(self):
        pass


class FakeSMTP:
    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, pw):
        import smtplib
        if pw != "app-pass":
            raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")


def test_email_check(monkeypatch):
    from jarvis.integrations.earn_check import email_checks
    monkeypatch.delenv("JARVIS_EMAIL_PASSWORD", raising=False)
    assert email_checks({"email": {}})[0][0] == "TODO"
    assert "jarvis secret JARVIS_EMAIL_PASSWORD" in email_checks({"email": {"address": "me@gmail.com"}})[0][2]
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "app-pass")
    ok = email_checks({"email": {"address": "me@gmail.com"}}, FakeIMAP, FakeSMTP)
    assert ok == [("OK", "email", "reading works for me@gmail.com (3 unread)"), ("OK", "email", "sending works (nothing was sent)")]
    monkeypatch.setenv("JARVIS_EMAIL_PASSWORD", "my-normal-password")
    bad = email_checks({"email": {"address": "me@gmail.com"}}, FakeIMAP, FakeSMTP)
    assert [s for s, _, _ in bad] == ["FAIL", "FAIL"] and "app password" in bad[0][2]
