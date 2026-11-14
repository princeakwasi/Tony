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


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Each test starts with a free line, on a clock the test moves."""
    now = [1_000_000.0]
    monkeypatch.setattr(phone_call, "_clock", lambda: now[0])
    monkeypatch.setitem(phone_call._STATE, "sent_at", 0.0)
    monkeypatch.setitem(phone_call._STATE, "pending", None)
    return now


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


def test_refusals_and_outages_are_explained(clock):
    ok, what = phone_call.call(CFG, "x", http=Http("Error: user not authorized"))
    assert not ok and "CallMeBot_txtbot" in what
    clock[0] += 66
    ok, what = phone_call.call(CFG, "x", http=Http(boom=True))
    assert not ok and "couldn't reach" in what
    assert phone_call.seconds_until_free() == 0                # an outage doesn't use up the minute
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


# ---- 'error: two call': busy, not sent ---------------------------------------------------------------------------------

class Seq:
    """CallMeBot answering one thing after another."""

    def __init__(self, *texts):
        self.texts, self.got = list(texts), []

    def get(self, url, params=None, timeout=None):
        self.got.append(params)
        return SimpleNamespace(text=self.texts.pop(0), status_code=200)


def test_two_call_answer_is_busy_not_success():
    ok, what = phone_call.call(CFG, "x", http=Http("Error: two call"))
    assert not ok and what.startswith("busy")
    assert phone_call.busy_seconds(what) == phone_call.BUSY_DEFAULT
    assert phone_call.busy_seconds("busy: please wait 30 seconds") == 35


def test_busy_is_waited_out_then_called_again(clock):
    waits = []

    def sleep(s):
        waits.append(s)
        clock[0] += s
    h = Seq("Error: two call", "Call queued")
    ok, what = phone_call.call_patiently(CFG, "Reminder", http=h, sleep=sleep)
    assert ok and waits == [phone_call.BUSY_DEFAULT] and len(h.got) == 2


def test_still_busy_after_retries_falls_back_to_a_message(clock):
    said = []

    def sleep(s):
        clock[0] += s
    out = phone_call.ring_or_alert(CFG, "Pay rent", said.append, http=Seq(*["Error: two call"] * 3), sleep=sleep)
    assert "couldn't call" in out and "Pay rent" in said[0]


def test_test_call_when_busy_says_no_call_yet_and_rings_later(memory, monkeypatch):
    from jarvis.skills.telegram_skill import CallMe
    monkeypatch.setattr(phone_call, "call", lambda c, t, http=None: (False, "busy: CallMeBot answered “error: two call”"))
    timers = []

    class T:
        def __init__(self, secs, fn):
            self.secs, self.fn, self.daemon = secs, fn, False
            timers.append(self)

        def start(self):
            pass
    monkeypatch.setattr(threading, "Timer", T)
    tool = CallMe(SkillContext(config=CFG, memory=memory))
    out = tool.run(action="test")
    assert out.startswith("NO call was made yet") and "about 70 seconds" in out and "two call" in out
    assert len(timers) == 1 and timers[0].secs == 70
    again = tool.run(action="test")                                  # asking again doesn't stack another call
    assert again.startswith("NO new call was made: one is already scheduled") and len(timers) == 1


def test_saying_the_call_was_sent_without_one_is_caught():
    from jarvis.agent.loop import unbacked_claims
    assert unbacked_claims("I've sent the call request to your Telegram, Sir!", set())
    assert unbacked_claims("I'm calling you now.", set())
    assert not unbacked_claims("No call was made yet; I'll call you again in 70 seconds.", set())
    assert not unbacked_claims("I've sent the call request.", {"call_me"})


def test_usernames_and_phone_numbers():
    n = phone_call.normalise_user
    assert n("akwasi") == "@akwasi" and n("@akwasi") == "@akwasi"
    assert n("+233 24 123 4567") == "+233241234567" and n("233241234567") == "+233241234567"
    assert n("0244123456") == ""                                     # local: country code unknown, never guessed


def test_local_number_at_setup_asks_for_the_country_code(memory, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(tmp_path / "config.yaml"))
    from jarvis.skills.telegram_skill import CallMe
    with pytest.raises(SkillError, match="country code"):
        CallMe(SkillContext(config={}, memory=memory)).run(action="setup", username="0244123456")


def test_call_status_shows_callmebots_exact_reply_and_the_checklist():
    phone_call.call(CFG, "x", http=Http("Error: User @akwasi has not authorized CallMeBot"))
    out = phone_call.status_text(CFG)
    assert "has not authorized CallMeBot" in out and "@CallMeBot_txtbot" in out and "Privacy and Security > Calls" in out


def test_a_refused_test_call_includes_the_checklist(memory, monkeypatch):
    from jarvis.skills.telegram_skill import CallMe
    monkeypatch.setattr(phone_call, "call", lambda c, t, http=None: (False, "the calling service refused: error"))
    with pytest.raises(SkillError, match="NO call was made.*Privacy and Security"):
        CallMe(SkillContext(config=CFG, memory=memory)).run(action="test")



def test_tony_never_sends_two_requests_within_a_minute(clock):
    h = Http("Call queued")
    assert phone_call.call(CFG, "first", http=h)[0]
    ok, what = phone_call.call(CFG, "second", http=h)
    assert not ok and "free in 65 seconds" in what and len(h.got) == 1        # CallMeBot wasn't even asked
    clock[0] += 66
    assert phone_call.call(CFG, "third", http=h)[0] and len(h.got) == 2


def test_a_success_reply_that_mentions_a_limit_is_still_success():
    ok, what = phone_call.call(CFG, "x", http=Http("Call queued to @akwasi. Note: max two calls per minute."))
    assert ok and "Call queued" in what
