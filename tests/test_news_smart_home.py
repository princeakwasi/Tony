"""News alerts, the private leaked-password check, and Alexa (smart home) through Voice Monkey / Home Assistant."""
import sys
import types

import pytest

from jarvis import channels, news_alerts
from jarvis import smart_home as sh
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError
from jarvis.skills.news_alert_skill import NewsAlert
from jarvis.skills.security_skills import PasswordStrength
from jarvis.skills.smart_home_skill import SmartHome


# ---- news alerts -------------------------------------------------------------------------------------------------

@pytest.fixture
def news(monkeypatch):
    feed = {"stories": [{"title": "Cedi steadies", "source": "GNA", "date": "2026-12-12", "url": "https://gna.org/1"}]}
    monkeypatch.setattr(news_alerts, "headlines", lambda topic, n=10: list(feed["stories"]))
    clock = {"t": 1000.0}
    monkeypatch.setattr(news_alerts, "_clock", lambda: clock["t"])
    return feed, clock


def test_only_new_stories_are_sent_and_each_once(memory, news):
    feed, clock = news
    out = NewsAlert(SkillContext(config={}, memory=memory, router=None)).run(topic="cedi", every_hours=6)
    assert "every 6 hours" in out
    sent = []
    assert news_alerts.run_due(memory, sent.append) == 0                  # not due yet
    clock["t"] += 6 * 3600 + 1
    news_alerts.run_due(memory, sent.append)
    assert sent == []                                                      # what was out already isn't news
    feed["stories"].insert(0, {"title": "Cedi gains 3% on dollar", "source": "Citi", "date": "2026-12-13",
                               "url": "https://citi.com/2?utm=x"})
    clock["t"] += 6 * 3600 + 1
    news_alerts.run_due(memory, sent.append)
    assert len(sent) == 1 and "Cedi gains 3% on dollar (Citi, 2026-12-13)" in sent[0] and "https://citi.com/2" in sent[0]
    clock["t"] += 6 * 3600 + 1
    news_alerts.run_due(memory, sent.append)
    assert len(sent) == 1                                                  # never twice


def test_a_story_that_could_not_be_sent_is_sent_next_time(memory, news):
    feed, clock = news
    news_alerts.add(memory, "cedi", 1)
    feed["stories"].append({"title": "New", "url": "https://n/1"})
    clock["t"] += 3601

    def down(text):
        raise RuntimeError("telegram down")
    news_alerts.run_due(memory, down)
    clock["t"] += 3601
    sent = []
    news_alerts.run_due(memory, sent.append)
    assert len(sent) == 1 and "New" in sent[0]


def test_alerts_are_listed_changed_and_stopped(memory, news):
    s = NewsAlert(SkillContext(config={}, memory=memory, router=None))
    s.run(topic="cedi")
    s.run(topic="Ghana elections", every_hours=12)
    assert "“cedi”, checked every 6 hours" in s.run(action="list") and "every 12 hours" in s.run(action="list")
    assert "now checked every 3 hours" in s.run(action="change", which="cedi", every_hours=3)
    assert len(news_alerts.load(memory)) == 2                              # changed, not a second one
    assert "Stopped: “Ghana elections”" in s.run(action="stop", which="elections")
    assert [r["topic"] for r in news_alerts.load(memory)] == ["cedi"]


def test_headlines_fall_back_to_google_news(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("ratelimit")
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=broken))
    rss = (b"<rss><channel><item><title>Cedi rises - MyJoyOnline</title><link>https://news.google.com/a</link>"
           b"<source>MyJoyOnline</source><pubDate>Sat, 12 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>")
    monkeypatch.setattr(news_alerts.httpx, "get", lambda url, **k: types.SimpleNamespace(content=rss,
                                                                                        raise_for_status=lambda: None))
    assert news_alerts.headlines("cedi") == [{"title": "Cedi rises", "source": "MyJoyOnline",
                                              "date": "Sat, 12 Dec 2026", "url": "https://news.google.com/a"}]


def test_the_runtime_checks_news_alerts_with_the_page_watches():
    import inspect

    from jarvis.runtime import Runtime
    assert "news_alerts.run_due(self.app.memory, notify=say)" in inspect.getsource(Runtime._start_watchers)


# ---- the leaked-password check, asked privately ----------------------------------------------------------------

class Secret:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def ask_secret(self, q, seconds):
        self.asked.append(q)
        return self.answer


def test_their_own_password_is_asked_privately_and_never_comes_back(monkeypatch):
    import jarvis.skills.security_skills as ss
    seen = {}
    monkeypatch.setattr(ss, "audit_password", lambda pw, check_breaches=True: seen.setdefault("pw", pw) and "AUDIT")
    monkeypatch.setattr(ss, "format_audit", lambda a: "Found in 3 breaches: change it.")
    ch = Secret("Hunter2-Accra")
    channels.use(ch)
    try:
        out = PasswordStrength(SkillContext(config={}, memory=None, router=None)).run()
    finally:
        channels.use(None)
    assert seen["pw"] == "Hunter2-Accra" and "only the first 5 characters" in ch.asked[0]
    assert "Found in 3 breaches" in out and "Hunter2" not in out and "given privately" in out


def test_with_nobody_to_ask_privately_it_says_so(monkeypatch):
    with pytest.raises(SkillError, match="only be given privately"):
        PasswordStrength(SkillContext(config={}, memory=None, router=None)).run()


def test_the_tool_no_longer_demands_a_password_in_chat():
    p = PasswordStrength.parameters
    assert "required" not in p and "WITHOUT a password" in PasswordStrength.description


# ---- Alexa / smart home ------------------------------------------------------------------------------------------

class Resp:
    def __init__(self, code=200, data=None):
        self.status_code, self._d, self.text = code, data if data is not None else {"success": True}, ""

    def json(self):
        return self._d


def home(memory, routines=None, echo=""):
    return SmartHome(SkillContext(config={"smart_home": {"routines": routines or {}, "echo": echo}}, memory=memory,
                                  router=None))


def test_a_routine_is_triggered_through_voice_monkey(memory, monkeypatch):
    monkeypatch.setenv("VOICEMONKEY_TOKEN", "vt")
    calls = []
    monkeypatch.setattr(sh.httpx, "get", lambda url, params, timeout: calls.append((url, params)) or Resp())
    s = home(memory, {"living room lights on": "lights-on", "living room lights off": "lights-off"})
    out = s.run(what="turn on the lights in the living room")
    assert calls == [("https://api-v2.voicemonkey.io/trigger", {"token": "vt", "device": "lights-on"})]
    assert "living room lights on" in out and "sent" in out
    s.run(what="living room lights off")
    assert calls[-1][1]["device"] == "lights-off"                         # never "on" for "off"


def test_lights_on_never_runs_lights_off():
    cfg = {"smart_home": {"routines": {"lights off": "lights-off"}}}
    assert sh.find_routine(cfg, "lights on") is None


def test_the_echo_speaks_an_announcement(memory, monkeypatch):
    monkeypatch.setenv("VOICEMONKEY_TOKEN", "vt")
    calls = []
    monkeypatch.setattr(sh.httpx, "get", lambda url, params, timeout: calls.append((url, params)) or Resp())
    home(memory, echo="kitchen-echo").run(action="announce", text="Dinner is ready")
    assert calls == [("https://api-v2.voicemonkey.io/announcement",
                      {"token": "vt", "device": "kitchen-echo", "text": "Dinner is ready"})]


def test_routines_and_the_echo_can_be_told_in_chat(memory, monkeypatch):
    monkeypatch.setenv("VOICEMONKEY_TOKEN", "vt")
    calls = []
    monkeypatch.setattr(sh.httpx, "get", lambda url, params, timeout: calls.append(params) or Resp())
    s = home(memory)
    s.run(action="save", routine="Bedroom fan on", device="fan-on", echo="bedroom-echo")
    s.run(what="bedroom fan on")
    s.run(action="announce", text="hi")
    assert calls[0]["device"] == "fan-on" and calls[1]["device"] == "bedroom-echo"


def test_not_connected_gives_the_setup_steps(memory):
    with pytest.raises(SkillError, match=r"(?s)Voice Monkey token.*Alexa app"):
        home(memory, {"lights on": "lights-on"}).run(what="lights on")


def test_an_unknown_routine_says_what_it_can_do(memory, monkeypatch):
    monkeypatch.setenv("VOICEMONKEY_TOKEN", "vt")
    with pytest.raises(SkillError, match="no Alexa routine for “open the garage”.*lights on"):
        home(memory, {"lights on": "lights-on"}).run(what="open the garage")


def test_locks_and_doors_need_the_users_ok_lights_do_not():
    s = SmartHome
    assert s.is_risky(s, {"action": "do", "what": "unlock the front door"})
    assert not s.is_risky(s, {"action": "do", "what": "living room lights on"})


def test_a_refusal_from_voice_monkey_is_reported(memory, monkeypatch):
    monkeypatch.setenv("VOICEMONKEY_TOKEN", "vt")
    monkeypatch.setattr(sh.httpx, "get", lambda *a, **k: Resp(200, {"success": False, "error": "device not found"}))
    with pytest.raises(SkillError, match="device not found"):
        home(memory, {"lights on": "lights-on"}).run(what="lights on")


def test_home_assistant_services_work_too(memory, monkeypatch):
    monkeypatch.setenv("HOME_ASSISTANT_TOKEN", "ht")
    sent = []
    monkeypatch.setattr(sh.httpx, "post", lambda url, json, timeout, headers: sent.append((url, json, headers)) or Resp())
    s = SmartHome(SkillContext(config={"smart_home": {"home_assistant_url": "http://ha.local:8123",
                                                      "routines": {"fan on": "ha:switch.turn_on:switch.fan"}}},
                               memory=memory, router=None))
    s.run(what="fan on")
    assert sent == [("http://ha.local:8123/api/services/switch/turn_on", {"entity_id": "switch.fan"},
                     {"Authorization": "Bearer ht"})]
