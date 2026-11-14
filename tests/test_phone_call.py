"""Tony rings the user on Telegram (through CallMeBot) for 'call me' reminders and approvals left waiting, with a loud
message + voice note when a call can't be made."""
import threading
import time
from types import SimpleNamespace

import pytest

from jarvis.integrations import phone_call
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError

CFG = {"telegram": {"call": {"username": "akwasi", "approval_after_seconds": 1}}}


class Http:
    def __init__(self, text="Call queued", status=200, boom=False):
        self.text, self.status, self.boom, self.got = text, status, boom, []

    def get(self, url, params=None, timeout=None):
        self.got.append((url, params))
        if self.boom:
            raise ConnectionError("down")
        return SimpleNamespace(text=self.text, status_code=self.status)


def test_a_call_asks_callmebot_to_ring_the_username():
    h = Http()
    ok, what = phone_call.call(CFG, "Reminder: take your medicine https://x.y/z", http=h)
    url, params = h.got[0]
    assert ok and url == phone_call.DEFAULT_URL and params["user"] == "@akwasi"
    assert params["text"] == "Reminder: take your medicine" and "http" not in params["text"]


def test_refusals_and_outages_are_explained():
    ok, what = phone_call.call(CFG, "x", http=Http("Error: user not authorized"))
    assert not ok and "CallMeBot_txtbot" in what
    ok, what = phone_call.call(CFG, "x", http=Http(boom=True))
    assert not ok and "couldn't reach" in what
    ok, what = phone_call.call({}, "x", http=Http())
    assert not ok and "set up calls" in what


def test_long_texts_are_cut_for_speaking():
    assert len(phone_call.speakable("word " * 200)) <= phone_call.MAX_TEXT


def test_falls_back_to_a_loud_message_and_voice_note():
    said, voiced = [], []
    out = phone_call.ring_or_alert(CFG, "Pay the rent", said.append, voiced.append, http=Http(boom=True))
    assert "couldn't call" in out and "Pay the rent" in said[0] and voiced == ["Pay the rent"]


def test_reminder_can_be_set_to_call(memory):
    from jarvis.skills.reminders import CALL_MARK, SetReminder
    out = SetReminder(SkillContext(config=CFG, memory=memory)).run(text="take my medicine", in_minutes=30, call=True)
    assert "I'll call you on Telegram then" in out
    assert memory.pending_reminders()[0]["text"] == f"{CALL_MARK} take my medicine"
    out = SetReminder(SkillContext(config={}, memory=memory)).run(text="x", in_minutes=5, call=True)
    assert "Calls aren't set up yet" in out


def test_a_due_call_reminder_rings_and_shows(monkeypatch):
    from jarvis.runtime import Runtime
    rang, done = [], threading.Event()
    monkeypatch.setattr(phone_call, "ring_or_alert", lambda cfg, text, notify, voice=None, http=None:
                        (rang.append(text), done.set()) and "called")
    said = []
    app = SimpleNamespace(cfg=CFG, agent=SimpleNamespace(name="Tony", inject_assistant=lambda t: None))
    rt = Runtime(app, [])
    rt.say = lambda m, alert=False, remember=True, speech=None: said.append(m)
    rt._reminder_fired({"text": "📞 take my medicine"})
    assert done.wait(5) and said == ["⏰ Reminder: take my medicine"] and "take my medicine" in rang[0]
    rang.clear()
    rt._reminder_fired({"text": "water the plants"})            # not marked: no call
    time.sleep(0.2)
    assert not rang


class FakeBot:
    def __init__(self, answer_after=None):
        self.app, self.name, self.sent, self.pending = SimpleNamespace(cfg=CFG), "Tony", [], {}
        self.answer_after = answer_after

    def new_pending(self, chat, kind, options=None):
        self.pending["t"] = SimpleNamespace(event=threading.Event(), result=None)
        return "t"

    def send(self, chat, text, buttons=None):
        self.sent.append(text)

    def wait(self, token, default):
        p = self.pending[token]
        if self.answer_after is not None:
            time.sleep(self.answer_after)
            p.result = True
            p.event.set()
            return True
        p.event.wait(2.5)
        return default

    def _voice_reply(self, chat, text):
        pass


def test_an_approval_left_waiting_rings_the_user(monkeypatch):
    from jarvis.integrations.telegram import TelegramChannel
    rang = []
    monkeypatch.setattr(phone_call, "ring_or_alert", lambda cfg, text, notify, voice=None, http=None: rang.append(text))
    assert TelegramChannel(FakeBot(), 1).confirm("publish draft #12 to Blogger") is False
    assert rang and "needs your approval to publish draft #12" in rang[0]


def test_a_quick_answer_means_no_call(monkeypatch):
    from jarvis.integrations.telegram import TelegramChannel
    rang = []
    monkeypatch.setattr(phone_call, "ring_or_alert", lambda *a, **k: rang.append(1))
    assert TelegramChannel(FakeBot(answer_after=0.1), 1).confirm("publish") is True
    time.sleep(1.3)
    assert not rang


def test_setup_and_test_call(memory, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(tmp_path / "config.yaml"))
    from jarvis.skills.telegram_skill import CallMe
    cfg = {}
    tool = CallMe(SkillContext(config=cfg, memory=memory))
    with pytest.raises(SkillError, match="aren't set up"):
        tool.run(action="test")
    out = tool.run(action="setup", username="akwasi", approval_after_seconds=90)
    assert "@akwasi" in out and "CallMeBot_txtbot" in out and "90 s" in out
    assert "username: '@akwasi'" in (tmp_path / "config.yaml").read_text()
    monkeypatch.setattr(phone_call, "call", lambda c, t, http=None: (True, "called you on Telegram"))
    assert tool.run(action="test") == "Calling you on Telegram now."


@pytest.mark.parametrize("q", ["call me in 30 minutes to remind me to take my medicine", "set up calls",
                               "test call", "ring me when it's time"])
def test_requests_reach_the_tools(memory, embedder, q):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    names = [s.name for s in reg.select(q, 6)]
    assert "call_me" in names or "set_reminder" in names
