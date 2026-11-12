"""Connecting Google from a phone: Tony sends a link, the user sends back the address Google ended on, and the
one-time code never reaches an AI model or the chat history."""
import json
import os
import time
import urllib.request

import pytest

from conftest import ScriptedLLM
from jarvis.agent import Agent
from jarvis.integrations import gcal, google_auth
from jarvis.integrations.google_auth import GoogleAuth, GoogleAuthError, parse_redirect
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.google_connect import STATUS_DIRECT, ConnectGoogle, status_text
from jarvis.skills.shell import Shell, own_cli
import re

SCOPE_ALL = " ".join(google_auth.SCOPES)


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


class FakeHTTP:
    def __init__(self, scope=SCOPE_ALL, code=200):
        self.posts, self.scope, self.code = [], scope, code

    def post(self, url, data=None, timeout=None):
        self.posts.append(data)
        return Resp(self.code, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": self.scope})


@pytest.fixture
def cfg(tmp_path):
    sec = tmp_path / "client.json"
    sec.write_text(json.dumps({"installed": {"client_id": "cid.apps", "client_secret": "s", "project_id": "tony-blog-123"}}))
    return {"google": {"client_secret": str(sec), "token": str(tmp_path / "token.json")}}


def auth(cfg):
    return google_auth.from_config(cfg)


def redirect_for(a, code="4/0Abc", state=None):
    p = a.pending()
    return f"{p['redirect']}/?state={state or p['state']}&code={code}&scope=x"


def test_link_is_made_and_the_pending_sign_in_is_private(cfg):
    a = auth(cfg)
    url = a.start_remote_login(listen=False)
    assert url.startswith("https://accounts.google.com/") and "calendar.events" in url and "127.0.0.1%3A8765" in url
    assert a.pending()["state"] in url
    if os.name != "nt":
        assert oct(a.pending_path.stat().st_mode)[-3:] == "600"


def test_pasted_address_finishes_the_sign_in(cfg):
    a = auth(cfg)
    a.start_remote_login(listen=False)
    http = FakeHTTP()
    assert a.finish_remote_login("here: " + redirect_for(a) + " thanks", http=http)
    assert http.posts[0]["code"] == "4/0Abc" and http.posts[0]["redirect_uri"] == "http://127.0.0.1:8765"
    assert "calendar" in json.loads(a.token_path.read_text())["scope"] and not a.pending()


def test_old_or_wrong_addresses_are_refused_plainly(cfg):
    a = auth(cfg)
    a.start_remote_login(listen=False)
    with pytest.raises(GoogleAuthError, match="older sign-in link"):
        a.finish_remote_login(redirect_for(a, state="nope"), http=FakeHTTP())
    with pytest.raises(GoogleAuthError, match="wasn't allowed"):
        a.finish_remote_login("http://127.0.0.1:8765/?error=access_denied&state=x", http=FakeHTTP())
    a.start_remote_login(listen=False)
    p = json.loads(a.pending_path.read_text())
    p["created"] = time.time() - 3600
    a.pending_path.write_text(json.dumps(p))
    with pytest.raises(GoogleAuthError, match="too old"):
        a.finish_remote_login("http://127.0.0.1:8765/?state=s&code=c", http=FakeHTTP())


def test_opened_on_the_laptop_it_finishes_by_itself(cfg, monkeypatch):
    monkeypatch.setattr(google_auth.httpx, "post", FakeHTTP().post)
    told = []
    monkeypatch.setattr(google_auth, "_listeners", [told.append])
    a = auth(cfg)
    a.start_remote_login(listen=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    page = opener.open(redirect_for(a), timeout=10).read().decode()
    assert "Signed in" in page and told and a.token_path.is_file()


def test_parse_redirect_only_takes_sign_in_addresses():
    assert parse_redirect("localhost:5000/?code=abc&state=s")["code"] == "abc"
    assert not parse_redirect("my blog is http://example.com/?code=1")
    assert not parse_redirect("Is Tony connected to my calendar")


def test_skill_sends_the_link_with_simple_steps(cfg):
    out = ConnectGoogle(SkillContext(config=cfg, memory=None, router=None)).run()
    assert "accounts.google.com" in out and "calendar-json.googleapis.com?project=tony-blog-123" in out
    assert "can't be reached" in out and "send it to me here" in out
    auth(cfg).pending_path.unlink()


def test_agent_finishes_it_without_any_model_seeing_the_code(cfg, memory, embedder, monkeypatch):
    monkeypatch.setattr(gcal, "list_events", lambda *a, **k: [{"x": 1}, {"x": 2}])
    a = auth(cfg)
    a.start_remote_login(listen=False)
    monkeypatch.setattr(google_auth.httpx, "post", FakeHTTP().post)
    llm = ScriptedLLM([])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory, router=router), embedder)
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    answer = agent.run(redirect_for(a, code="4/0SECRETCODE"))
    assert "Connected" in answer and "2 events" in answer and not llm.calls
    assert "SECRETCODE" not in json.dumps(memory.recent_messages(50, max_age_hours=1), default=str)
    assert "SECRETCODE" not in json.dumps(agent.history)


def test_calendar_api_switched_off_gives_the_enable_link(cfg, memory, monkeypatch):
    def off(*a, **k):
        raise gcal.CalendarError("the Google Calendar API is turned off: turn on ...")
    monkeypatch.setattr(gcal, "list_events", off)
    a = auth(cfg)
    a.start_remote_login(listen=False)
    a.finish_remote_login(redirect_for(a), http=FakeHTTP())
    from jarvis.skills.google_connect import connected_message
    assert "tap 'Enable'" in connected_message(cfg) and "project=tony-blog-123" in connected_message(cfg)


@pytest.mark.parametrize("q", ["Is Tony connected to my calendar", "is my google calendar linked?",
                               "are you connected to my calendar"])
def test_is_it_connected_is_answered_for_real(q):
    assert re.search(STATUS_DIRECT, q, re.I)


@pytest.mark.parametrize("q", ["connect my calendar", "how do I connect my calendar", "Send it to me here so you connected"])
def test_requests_to_connect_go_to_the_model(q):
    assert not re.search(STATUS_DIRECT, q, re.I)


def test_status_says_why_not(cfg):
    ctx = SkillContext(config=cfg, memory=None, router=None)
    assert "not signed in to Google yet" in status_text(ctx)
    auth(cfg).token_path.write_text(json.dumps({"refresh_token": "r", "scope": "https://www.googleapis.com/auth/blogger"}))
    assert "didn't include Calendar" in status_text(ctx)


def test_connect_requests_offer_the_tool(cfg, memory, embedder):
    reg = SkillRegistry.discover(SkillContext(config=cfg, memory=memory, router=None), embedder)
    for q in ("Send it to me here so you connected", "connect my google calendar", "link my calendar to Tony"):
        assert "connect_google" in [s.name for s in reg.select(q, 6)], q


def test_shell_runs_tonys_own_command_and_never_google_auth():
    import sys
    assert own_cli("jarvis doctor") == f'"{sys.executable}" -m jarvis doctor'
    assert own_cli("jarvisx run") == "jarvisx run" and own_cli("echo jarvis") == "echo jarvis"
    assert "connect_google" in Shell(SkillContext(config={}, memory=None, router=None)).precheck(
        {"command": "jarvis google-auth"})


from test_telegram import make, msg, drain  # noqa: E402,F401  (make is a fixture)


def test_telegram_deletes_the_message_with_the_code(make):
    bot, api, llm = make([])
    bot.handle_update(msg("http://127.0.0.1:8765/?state=a&code=4/0secret"))
    assert any(m == "deleteMessage" for m, _ in api.calls)
    drain(bot)
    assert not llm.calls                      # no pending sign-in: still never sent to a model
