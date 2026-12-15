"""The dashboard side of Tony's ears (jarvis/ears.py): the state the page reads, the Hey Tony switch, and the page standing
down when he is already listening by himself (two listeners would both answer "Yes, Sir?")."""
import time

import httpx
import pytest

from jarvis.integrations.web import WebOutput
from test_hands_free import INIT, _chromium, server, state, until   # noqa: F401  (the fixture and helpers)


class FakeEars:
    def __init__(self, muted=False):
        self.muted, self.log = muted, []

    def status(self):
        return {"active": True, "state": "muted" if self.muted else "listening", "note": "", "muted": self.muted}

    def mute(self, minutes=None):
        self.muted = True
        self.log.append(("mute", minutes))

    def unmute(self):
        self.muted = False
        self.log.append(("unmute",))


def post(srv, body):
    return httpx.post(srv.url + "/api/ears", json=body, timeout=5)


def test_the_state_says_whether_he_hears_you_by_himself(server):
    srv, app = server
    assert state(srv)["ears"] == {"active": False, "state": "off", "note": "", "muted": False}
    app.ears = FakeEars()
    assert state(srv)["ears"] == {"active": True, "state": "listening", "note": "", "muted": False}


def test_the_switch_mutes_and_unmutes_his_ears(server):
    srv, app = server
    assert post(srv, {"action": "pause"}).status_code == 404          # no ears on this computer: say so
    app.ears = FakeEars()
    r = post(srv, {"action": "pause"})
    assert r.status_code == 200 and r.json()["muted"] is True and app.ears.log == [("mute", 60 * 24 * 365)]
    r = post(srv, {"action": "resume"})
    assert r.json()["muted"] is False and app.ears.log[-1] == ("unmute",)
    assert post(srv, {"action": "dance"}).status_code == 400


def test_what_he_already_said_aloud_is_shown_but_not_read_again():
    box = WebOutput()
    box.notify("🎙 hello\n\nHi.", False, silent=True)
    box.notify("Reminder", False)
    a, b = box.recent()["messages"]
    assert a["speech"] == "" and b["speech"] == "Reminder"


@pytest.fixture
def ears_page(server):
    srv, app = server
    app.cfg["dashboard"] = {"boot": {"enabled": False}}
    app.cfg["user"] = {"address_as": "Sir"}
    app.cfg["assistant"] = {"name": "Tony"}
    app.ears = FakeEars()
    pw, browser = _chromium()
    pg = browser.new_page()
    pg.add_init_script(INIT)
    pg.goto(srv.url + "/?theme=hud")
    yield pg, srv, app
    browser.close()
    pw.stop()


def test_the_page_stands_down_when_he_already_listens(ears_page):
    pg, srv, app = ears_page
    until(pg, "document.getElementById('f-wake').innerText.includes('WITHOUT THIS PAGE')")
    time.sleep(1)
    assert not pg.evaluate("!!window.__wakeSR()")                       # no second listener in the browser
    assert "hey tony" in pg.inner_text("#prompt").lower()


def test_the_page_switch_mutes_his_ears(ears_page):
    pg, srv, app = ears_page
    until(pg, "document.getElementById('f-wake').innerText.includes('WITHOUT THIS PAGE')")
    pg.click("#t-wake")
    until(pg, "document.getElementById('f-wake').innerText.includes('MUTED')")
    assert app.ears.muted
    pg.click("#t-wake")
    until(pg, "document.getElementById('f-wake').innerText.includes('WITHOUT THIS PAGE')")
    assert not app.ears.muted


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="needs Node")
def test_the_page_and_the_microphone_side_agree_on_what_a_call_is():
    """The same rule lives twice (dashboard_hud.html and jarvis/ears.py): they must not drift apart."""
    from jarvis.ears import wake_parse
    from test_hands_free import _parse
    said = ["Hey Tony", "hey tony.", "Tony", "Tony, what's the weather in Kumasi?", "Hey Tony what time is it",
            "ok tony open my notes", "so hey tony stop", "what's the weather hey tony", "hey toni what's up",
            "hey tone what's up", "tonny what time is it", "hey tommy what's up", "I hate Tony, what is the weather",
            "I told Tony to stop", "Tony's birthday is today", "tone down the music", "hey there", "", "toby",
            "Donnie is here", "the tommy gun", "Tommy", "Donnie?", "hi tony", "hello tony, stop"]
    assert [wake_parse(t, "Tony") for t in said] == _parse(*said)
