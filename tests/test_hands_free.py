"""Hands-free "Hey Tony": the page listens for his name, answers "Yes, Sir?", records until you stop talking and sends it.

It was off by default and only reacted when the command came in the same breath ("Hey Tony" alone did nothing, and
nothing showed it had heard). The wake-phrase parser is checked in Node (no browser); the flow is driven in a real
Chromium with a fake speech recogniser, microphone and voice (skipped where Playwright/Chromium aren't installed)."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from jarvis.integrations.web import DashboardServer
from test_web import make_app, wait_for

HTML = Path(__file__).resolve().parent.parent / "jarvis" / "integrations" / "dashboard_hud.html"


# ---------------------------------------------------------------- server: the default and how he addresses you
@pytest.fixture
def server(memory, embedder):
    app = make_app(memory, embedder, ["Hello from Tony."])
    srv = DashboardServer(app, "127.0.0.1", 0)
    srv.start()
    yield srv, app
    srv.stop()


def state(srv):
    return httpx.get(srv.url + "/api/state", timeout=5).json()


def test_hands_free_is_on_by_default_and_knows_how_to_address_you(server):
    srv, app = server
    assert state(srv)["hands_free"] == {"default": True, "address": ""}
    app.cfg["user"] = {"address_as": "Sir"}
    app.cfg["dashboard"] = {"hands_free": False}
    assert state(srv)["hands_free"] == {"default": False, "address": "Sir"}


# ---------------------------------------------------------------- the wake phrase (pure function, run in Node)
def _parse(*texts, name="Tony"):
    src = HTML.read_text(encoding="utf-8")
    a, b = src.index("const HEY_WORDS"), src.index("window.wakeParse=wakeParse;")
    js = (f"const document={{title:{json.dumps(name)}}};\n{src[a:b]}\n"
          f"for (const t of {json.dumps(list(texts))}) console.log(JSON.stringify(wakeParse(t)));")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    return [json.loads(x) for x in out.strip().splitlines()]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_wake_phrase_parsing():
    got = _parse("Hey Tony", "hey tony.", "Tony", "Tony, what's the weather in Kumasi?", "Hey Tony what time is it",
                 "ok tony open my notes", "so hey tony stop", "what's the weather hey tony", "hey toni what's up",
                 "hey tone what's up", "tonny what time is it", "hey tommy what's up",
                 # not calls: his name used in passing, or just similar words
                 "I told Tony to stop", "Tony's birthday is today", "tone down the music", "hey there", "", "toby")
    assert got[:12] == [{"command": ""}, {"command": ""}, {"command": ""},
                        {"command": "what's the weather in Kumasi?"}, {"command": "what time is it"},
                        {"command": "open my notes"}, {"command": "stop"}, {"command": "what's the weather"},
                        {"command": "what's up"}, {"command": "what's up"}, {"command": "what time is it"}, {"command": "what's up"}]
    assert got[12:] == [None] * 6


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_wake_phrase_follows_his_name():
    assert _parse("hey jarvis play music", "hey tony", name="Jarvis") == [{"command": "play music"}, None]


# ---------------------------------------------------------------- the flow, in a real browser
def _chromium():
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    args = ["--autoplay-policy=no-user-gesture-required"]
    tries = [{}] + [{"executable_path": p} for p in (os.environ.get("CHROMIUM_PATH"), "/opt/pw-browsers/chromium") if p]
    err = None
    for extra in tries:
        try:
            return pw, pw.chromium.launch(args=args, **extra)
        except Exception as e:                    # Playwright is there but its own browser isn't
            err = e
    pw.stop()
    pytest.skip(f"no Chromium here: {err}")


INIT = r"""
window.__srs = []; window.__said = [];
class FakeSR { constructor(){ this.continuous=false; this.interimResults=false; this.maxAlternatives=1; window.__srs.push(this); }
  start(){ this.active=true; setTimeout(()=>this.onstart&&this.onstart(),0); }
  stop(){ if(!this.active)return; this.active=false; setTimeout(()=>this.onend&&this.onend(),0); }
  abort(){ this.stop(); } }
window.SpeechRecognition = window.webkitSpeechRecognition = FakeSR;
window.__wakeSR = () => [...window.__srs].reverse().find(x => x.active && x.continuous && !x.interimResults);
window.__hear = (text) => { const r = window.__wakeSR(); const res=[{transcript:text,confidence:.9}]; res.isFinal=true;
  r.onresult({resultIndex:0, results:[res]}); };
speechSynthesis.speak = (u) => { window.__said.push(u.text);
  setTimeout(()=>u.dispatchEvent(new Event('end')), 30); };           // a voice that "speaks" instantly
(() => { const ac = new AudioContext(), dest = ac.createMediaStreamDestination(), osc = ac.createOscillator(), g = ac.createGain();
  g.gain.value = 0; osc.connect(g); g.connect(dest); osc.start();
  let pulse = null;                              // speech isn't a steady tone: it rises and falls every syllable
  window.__mic = { talk(on){ clearInterval(pulse); g.gain.value = 0;
    if (on) { let hi = true; pulse = setInterval(() => { g.gain.value = (hi = !hi) ? 0.3 : 0.01; }, 120); } } };
  navigator.mediaDevices.getUserMedia = async () => dest.stream; })();
"""


@pytest.fixture
def page(server):
    srv, app = server
    app.cfg["dashboard"] = {"boot": {"enabled": False}}
    app.cfg["user"] = {"address_as": "Sir"}
    app.cfg["assistant"] = {"name": "Tony"}
    pw, browser = _chromium()
    pg = browser.new_page()
    pg.add_init_script(INIT)
    pg.said_text = ""
    transcripts = ["what time is it"]
    pg.route("**/api/transcribe", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"text": transcripts.pop(0) if transcripts else ""})))
    pg.goto(srv.url + "/?theme=hud")
    yield pg, srv, app
    browser.close()
    pw.stop()


def until(pg, js, timeout=8):
    pg.wait_for_function(js, timeout=timeout * 1000)


def thread_text(pg):
    return pg.evaluate("document.getElementById('thread').innerText")


def test_it_is_listening_without_touching_anything(page):
    pg, _, _ = page
    until(pg, "!!window.__wakeSR()")
    assert "LISTENING" in pg.inner_text("#f-wake")
    assert "hey tony" in pg.inner_text("#prompt").lower()


def test_just_his_name_makes_him_answer_then_listen_then_act(page):
    pg, _, _ = page
    until(pg, "!!window.__wakeSR()")
    pg.evaluate("window.__VAD.quiet = 500")
    pg.evaluate("window.__hear('Hey Tony')")
    until(pg, "window.__said[0] === 'Yes, Sir?'")                     # he says he heard you...
    until(pg, "window.__ptt && window.__ptt() && window.__ptt().auto")  # ...and is recording, no key held
    pg.evaluate("window.__mic.talk(true)")
    time.sleep(0.8)
    pg.evaluate("window.__mic.talk(false)")                           # you stop talking: he stops listening himself
    until(pg, "document.getElementById('thread').innerText.includes('Hello from Tony.')", 15)
    text = thread_text(pg)
    assert "what time is it" in text
    assert pg.evaluate("window.__said").count("Hello from Tony.") >= 1   # answered aloud although Voice mode is off
    until(pg, "!!window.__wakeSR()")                                  # and he's listening for the name again


def test_the_whole_request_in_one_breath_is_sent_without_a_beep(page):
    pg, _, _ = page
    until(pg, "!!window.__wakeSR()")
    pg.evaluate("window.__hear('Hey Tony, say hello to everyone')")
    until(pg, "document.getElementById('thread').innerText.includes('Hello from Tony.')", 15)
    assert "say hello to everyone" in thread_text(pg)
    assert "Yes, Sir?" not in pg.evaluate("window.__said")


def test_he_ignores_his_own_voice_and_talk_that_only_mentions_him(page):
    pg, _, _ = page
    until(pg, "!!window.__wakeSR()")
    pg.evaluate("speechSynthesis.speak(new SpeechSynthesisUtterance('Tony here. All systems are online.'))")
    time.sleep(0.2)                                                          # he finished; the recogniser answers a moment later
    pg.evaluate("window.__hear('Tony here all systems are online')")        # his words coming back through the speakers
    pg.evaluate("window.__hear('I told Tony to turn it off')")              # his name in passing, not a call
    time.sleep(0.6)
    assert pg.evaluate("document.querySelectorAll('#thread .msg.you, .fixheard').length") == 0
    assert not pg.evaluate("!!(window.__ptt && window.__ptt())")


def test_nobody_speaks_after_he_asks(page):
    pg, _, _ = page
    until(pg, "!!window.__wakeSR()")
    pg.evaluate("window.__VAD.wait = 1200")
    pg.evaluate("window.__hear('hey tony')")
    until(pg, "document.getElementById('prompt').textContent.includes('I heard nothing')", 12)
    until(pg, "!!window.__wakeSR()")                                  # back to listening for his name


def test_a_blocked_microphone_is_said_not_swallowed(page):
    pg, _, _ = page
    until(pg, "!!window.__wakeSR()")
    pg.evaluate("window.__wakeSR().onerror({error:'not-allowed'})")
    until(pg, "document.getElementById('f-wake').innerText.includes('BLOCKED')")
    assert "microphone" in pg.inner_text("#prompt").lower()


def test_switched_off_in_config_it_stays_off(server):
    srv, app = server
    app.cfg["dashboard"] = {"boot": {"enabled": False}, "hands_free": False}
    app.cfg["assistant"] = {"name": "Tony"}
    pw, browser = _chromium()
    try:
        pg = browser.new_page()
        pg.add_init_script(INIT)
        pg.goto(srv.url + "/?theme=hud")
        until(pg, "document.getElementById('f-wake').innerText.length > 0")
        time.sleep(1)
        assert pg.inner_text("#f-wake") == "OFF" and not pg.evaluate("!!window.__wakeSR()")
    finally:
        browser.close()
        pw.stop()
