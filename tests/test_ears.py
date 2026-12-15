"""Tony's ears (jarvis/ears.py): hearing his name from across the room with no browser, click or Space bar.

The microphone, the small speech model and the speakers are replaced by fakes here; the real model was tried by hand
on synthesized speech (see the commit message)."""
import io
import math
import struct
import threading
import time
import wave

import pytest

from jarvis import ears
from jarvis.ears import BLOCK, Ears, Segmenter, Sounds, strip_sources, wake_parse
from jarvis.voice import VoiceLoop, pcm_to_wav

QUIET = struct.pack("<480h", *([5, -5] * 240))                     # a room that isn't silent
LOUD = struct.pack("<480h", *[int(6000 * math.sin(i / 3)) for i in range(480)])   # someone talking
SPEECH_LIKE = [LOUD, LOUD, QUIET, LOUD, LOUD, LOUD, QUIET, LOUD]   # speech rises and falls every syllable


def utterance(blocks=30, dip=QUIET):
    """Speech: loud syllables with dips between them (the dips are never below the room's own noise)."""
    return ([dip if b is QUIET else b for b in SPEECH_LIKE] * (blocks // len(SPEECH_LIKE) + 1))[:blocks]


# ---------------------------------------------------------------------------------------------- the wake phrase
@pytest.mark.parametrize("said,command", [
    ("Hey Tony", ""), ("hey tony.", ""), ("Tommy", ""), ("Donnie?", ""), ("Tony", ""), ("Tony?", ""),
    ("Tony, what's the weather in Kumasi?", "what's the weather in Kumasi?"),
    ("Hey Tony what time is it", "what time is it"), ("ok tony open my notes", "open my notes"),
    ("so hey tony stop", "stop"), ("what's the weather hey tony", "what's the weather"),
    ("hey toni what's up", "what's up"), ("Hey Tommy, what's the weather", "what's the weather"),   # misheard names
    ("I hate Tony, what is the weather", "what is the weather"), ("tonny what time is it", "what time is it"),
])
def test_calls_he_answers(said, command):
    assert wake_parse(said, "Tony") == {"command": command}


@pytest.mark.parametrize("said", ["I told Tony to stop", "Tony's birthday is today", "tone down the music", "hey there",
                                  "", "toby", "Donnie is here", "the tommy gun"])
def test_talk_that_is_not_a_call(said):
    assert wake_parse(said, "Tony") is None


def test_he_answers_to_his_own_name():
    assert wake_parse("hey jarvis play music", "Jarvis") == {"command": "play music"}
    assert wake_parse("hey tony", "Jarvis") is None


def test_the_sources_list_is_not_read_aloud():
    assert strip_sources("It is 27 degrees.\n\nSources:\n[1](https://x.com)") == "It is 27 degrees."
    assert strip_sources("It is 27 degrees.\n\n**Sources**: [1](https://x.com)") == "It is 27 degrees."
    assert strip_sources("It is 27 degrees.\n**Sources:**\n- [1](https://x.com)") == "It is 27 degrees."
    assert strip_sources("No list here.") == "No list here."


# ---------------------------------------------------------------------------------------------- cutting the stream
def feed(seg, blocks):
    out = []
    for b in blocks:
        r = seg.feed(b)
        if r:
            out.append(r)
    return out


def test_an_utterance_is_cut_out_with_a_little_before_it():
    seg = Segmenter()
    got = feed(seg, [QUIET] * 20 + utterance(30) + [QUIET] * 30)
    assert len(got) == 1
    n = len(got[0]) // (BLOCK * 2)
    assert 30 <= n <= 30 + 10 + 24          # the words, some lead-in, then the quiet that ended it


def test_a_click_is_not_talking():
    assert feed(Segmenter(), [QUIET] * 20 + [LOUD, LOUD] + [QUIET] * 40) == []


def test_a_bare_name_ends_sooner_than_a_long_request():
    short, long = Segmenter(), Segmenter()
    short_end = next(i for i, b in enumerate([QUIET] * 20 + utterance(16) + [QUIET] * 40) if short.feed(b))
    long_end = next(i for i, b in enumerate([QUIET] * 20 + utterance(60) + [QUIET] * 40) if long.feed(b))
    assert (short_end - 20 - 16) < (long_end - 20 - 60)


def test_a_steady_hum_never_counts_as_talking_but_speech_over_it_does():
    hum = struct.pack("<480h", *[int(600 * math.sin(i / 5)) for i in range(480)])
    seg = Segmenter()
    assert feed(seg, [hum] * 200) == []
    assert len(feed(seg, utterance(30, dip=hum) + [hum] * 40)) == 1


def test_endless_talk_is_cut_at_the_limit():
    seg = Segmenter(max_s=2)
    assert len(feed(seg, utterance(300))) >= 4


# ---------------------------------------------------------------------------------------------- the engine
class FakeStream:
    def __init__(self, cb):
        self.cb, self.active, self.stopped = cb, False, False

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        self.stopped = True


class FakeSd:
    def __init__(self, fail=0):
        self.streams, self.fail = [], fail

    def RawInputStream(self, **kw):
        if self.fail > 0:
            self.fail -= 1
            raise OSError("no microphone")
        self.streams.append(FakeStream(kw["callback"]))
        return self.streams[-1]

    @property
    def stream(self):
        return self.streams[-1]


class FakeSpotter:
    """Says what each utterance 'was': the test queues the texts in order."""
    def __init__(self, texts=()):
        self.texts, self.heard = list(texts), 0

    def load(self):
        pass

    def text(self, pcm):
        self.heard += 1
        return self.texts.pop(0) if self.texts else ""


class FakeSounds:
    def __init__(self):
        self.played = []

    def prepare(self):
        pass

    def play(self, key):
        self.played.append(key)


class FakeApp:
    def __init__(self, listen=None):
        self.cfg = {"assistant": {"name": "Tony"}, "user": {"address_as": "Sir"}, "voice": {"listen": {"enabled": True, **(listen or {})}}}


def make_ears(texts, listen=None, sd=None):
    return Ears(FakeApp(listen), sd=sd or FakeSd(), spotter=FakeSpotter(texts), sounds=FakeSounds(),
                transcribe=lambda wav, name: "x", speaker=None, marker="/nonexistent/none")


def say(e, n=30, quiet=40):
    """Someone talks near the microphone (once he is waiting to hear)."""
    end = time.time() + 5
    while not e.listening and time.time() < end:
        time.sleep(0.005)
    for b in [QUIET] * 5 + utterance(n) + [QUIET] * quiet:
        e._callback(b, BLOCK, None, None)


def in_thread(fn):
    out = {}
    t = threading.Thread(target=lambda: out.update(r=fn()), daemon=True)
    t.start()
    return t, out


def test_a_request_in_the_same_breath_as_his_name_is_taken_as_it_is():
    e = make_ears(["Hey Tony, what's the weather"])
    t, out = in_thread(e.wait_for_wake)
    say(e)
    t.join(5)
    assert out["r"] is True and e._pending is not None and not e._ack_due
    wav = e.record_command()
    assert wave.open(io.BytesIO(wav)).getframerate() == 16000 and e.sounds.played == []   # no "Yes, Sir?": he already has it
    e.close()


def test_just_his_name_makes_him_answer_then_listen():
    e = make_ears(["Hey Tony"], {"wait_seconds": 3})
    t, out = in_thread(e.wait_for_wake)
    say(e, 12)
    t.join(5)
    assert out["r"] is True and e._pending is None and e._ack_due
    t2, out2 = in_thread(e.record_command)
    say(e, 40)                                            # the request, after "Yes, Sir?"
    t2.join(5)
    assert e.sounds.played == ["ack"] and len(out2["r"]) > 44
    e.close()


def test_talk_that_doesnt_call_him_is_checked_and_dropped():
    e = make_ears(["I told Tony to stop", "so anyway", "hey tony"])
    t, out = in_thread(e.wait_for_wake)
    say(e), say(e), say(e, 12)
    t.join(5)
    assert out["r"] is True and e.spotter.heard == 3
    e.close()


def test_nobody_answers_after_the_ack():
    e = make_ears(["tony"], {"wait_seconds": 0.3})
    t, out = in_thread(e.wait_for_wake)
    say(e, 12)
    t.join(5)
    t0 = time.time()
    assert e.record_command() == b"" and time.time() - t0 < 3 and e.sounds.played == ["ack"]
    e.close()


def test_a_muted_ear_hears_nothing_until_unmuted():
    e = make_ears(["hey tony"])
    e.mute(10)
    assert e.status()["muted"]
    t, out = in_thread(e.wait_for_wake)
    say(e, 12)
    time.sleep(0.4)
    assert e.spotter.heard == 0 and t.is_alive()          # nothing was even listened to
    e.unmute()
    say(e, 12)
    t.join(5)
    assert out["r"] is True
    e.close()


def test_shutting_down_ends_the_wait():
    e = make_ears([])
    t, out = in_thread(e.wait_for_wake)
    time.sleep(0.2)
    e.close()
    t.join(5)
    assert out["r"] is False


def test_a_missing_microphone_is_said_and_found_again(monkeypatch):
    e = make_ears(["hey tony"], sd=FakeSd(fail=1))
    gate = threading.Event()
    monkeypatch.setattr(e._stop, "wait", lambda s=None: gate.wait(5) or False)   # the ten-second retry pause, held open
    t, out = in_thread(e.wait_for_wake)
    end = time.time() + 3
    while e.state != "no microphone" and time.time() < end:
        time.sleep(0.01)
    seen = e.status()
    gate.set()                                            # the microphone is back
    say(e, 12)
    t.join(5)
    assert seen["state"] == "no microphone" and not seen["active"] and "no microphone" in seen["note"]
    assert out["r"] is True and e.state == "busy"
    e.close()


def test_the_small_model_failing_is_survived(monkeypatch):
    e = make_ears([])
    calls = []

    def flaky(pcm):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("model hiccup")
        return "tony"
    e.spotter.text = flaky
    t, out = in_thread(e.wait_for_wake)
    say(e, 12), say(e, 12)
    t.join(5)
    assert out["r"] is True and len(calls) == 2
    e.close()


def test_a_turn_runs_through_the_loop_and_is_shown_on_the_dashboard(memory, embedder):
    from test_voice import make_app
    app, _ = make_app(memory, embedder, ["Hello from Tony.\n\nSources:\n[1](https://example.com)"])
    e = Ears(app, sd=FakeSd(), spotter=FakeSpotter(["Hey Tony, say hello"]), sounds=FakeSounds(),
             transcribe=lambda wav, name: "Hey Tony, say hello", speaker=None, marker="/nonexistent/none")
    spoken, shown = [], []

    class Speaker:
        def say_blocking(self, text):
            spoken.append(text)
    loop = VoiceLoop(app, e, e._transcribe, Speaker(), announce=False, on_exchange=lambda s, a: shown.append((s, a)))
    t, out = in_thread(loop.handle_once)
    say(e)
    t.join(10)
    assert spoken == ["Hello from Tony."]                # no "Sources" read aloud
    assert shown and shown[0][0] == "say hello"          # his name is not part of the request
    e.close()


class ScriptedEngine:
    """An ears-like engine whose microphone is a script: what it records, and what it's told."""
    def __init__(self, ears):
        self.ears, self.wakes, self.worked, self.muted = ears, 1, 0, 0

    def wait_for_wake(self):
        self.wakes -= 1
        return self.wakes >= 0

    def record_command(self):
        return pcm_to_wav(b"\x00\x00" * 100)

    def clean_text(self, text):
        return self.ears.clean_text(text)

    def on_working(self):
        self.worked += 1

    def on_mute(self):
        self.muted += 1
        self.ears.mute()
        return "Okay, muted."

    def close(self):
        pass


def test_stop_listening_mutes_him_and_nothing_runs(memory, embedder):
    from test_voice import FakeSpeaker, make_app
    app, llm = make_app(memory, embedder, [])
    e = make_ears([])
    eng = ScriptedEngine(e)
    sp = FakeSpeaker()
    loop = VoiceLoop(app, eng, lambda wav, name: "Hey Tony, stop listening.", sp, announce=False)
    assert loop.handle_once() is True
    assert eng.muted == 1 and e.status()["muted"] and sp.spoken == ["Okay, muted."] and llm.calls == []


def test_a_slow_request_says_on_it_once_and_a_silent_wait_says_nothing(memory, embedder):
    from test_voice import FakeSpeaker, make_app
    app, llm = make_app(memory, embedder, ["Done."])
    eng = ScriptedEngine(make_ears([]))
    sp, shown = FakeSpeaker(), []
    loop = VoiceLoop(app, eng, lambda wav, name: "say hello", sp, announce=False, on_exchange=lambda s, a: shown.append((s, a)))
    assert loop.handle_once() is True
    assert sp.spoken == ["Done."] and shown == [("say hello", "Done.")] and eng.worked <= 1
    quiet = ScriptedEngine(make_ears([]))
    quiet.record_command = lambda: b""                     # he asked "Yes, Sir?" and nobody answered
    sp2 = FakeSpeaker()
    assert VoiceLoop(app, quiet, lambda wav, name: "x", sp2, announce=False).handle_once() is True
    assert sp2.spoken == []


# ---------------------------------------------------------------------------------------------- the quick replies
def test_the_quick_replies_are_made_once_and_played_from_memory():
    wav = io.BytesIO()
    with wave.open(wav, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(b"\x01\x00" * 100)

    class Player:
        def __init__(self):
            self.log = []

        def play_wav(self, data):
            self.log.append(("wav", len(data)))

        def beep(self):
            self.log.append("beep")
    made = []
    p = Player()
    s = Sounds({}, {"ack": "Yes, Sir?", "onit": "On it."}, p, synth=lambda text: made.append(text) or (wav.getvalue() if text != "On it." else None))
    s.prepare()
    s.play("ack"), s.play("onit")
    assert made == ["Yes, Sir?", "On it."] and p.log == [("wav", len(wav.getvalue())), "beep"]   # no recording -> a beep


# ---------------------------------------------------------------------------------------------- settings and starting
def test_off_unless_the_settings_turn_it_on(memory, embedder):
    assert ears.settings({})["enabled"] is False and ears.start(FakeApp({"enabled": False})) is None
    s = ears.settings(FakeApp({"model": "tiny.en", "ack": ""}).cfg)
    assert s["enabled"] and s["model"] == "tiny.en" and s["ack"] == "" and s["address"] == "Sir"
    assert ears.settings({"voice": {"listen": {}}})["ack"] == "Yes, {address}?"


def test_missing_parts_are_said_not_swallowed(monkeypatch, tmp_path):
    from jarvis import parts
    told = []
    e = Ears(FakeApp(), notify=told.append, spotter=FakeSpotter(), marker=tmp_path / "ready")
    monkeypatch.setattr(parts, "ensure_module", lambda m, **kw: (False, "I tried to install sounddevice and pip said: no"))
    assert e._prepare() is False
    assert e.status()["state"] == "needs parts" and "pip said" in told[0] and not e.status()["active"]


def test_first_time_he_says_he_can_hear_you_and_not_again(tmp_path):
    told = []
    e = Ears(FakeApp(), notify=told.append, sd=FakeSd(), spotter=FakeSpotter(), sounds=FakeSounds(), speaker=object(),
             marker=tmp_path / "ready")
    assert e._prepare() and "Hey Tony" in told[0] and e.state == "listening"
    again = Ears(FakeApp(), notify=told.append, sd=FakeSd(), spotter=FakeSpotter(), sounds=FakeSounds(), speaker=object(),
                 marker=tmp_path / "ready")
    assert again._prepare() and len(told) == 1


# ---------------------------------------------------------------------------------------------- the skill
def test_he_answers_whether_he_can_hear_you(monkeypatch):
    from jarvis.skills.base import SkillContext, SkillError
    from jarvis.skills.ears_skill import VoiceListening
    sk = VoiceListening(SkillContext(config=FakeApp().cfg, memory=None, router=None))
    monkeypatch.setattr(ears, "CURRENT", None)
    assert "may still be starting" in sk.run()
    e = make_ears([])
    monkeypatch.setattr(ears, "CURRENT", e)
    e._set("listening")
    assert "listening through the microphone" in sk.run()
    assert "stopped listening" in sk.run("pause") and "muted" in sk.run()
    assert "listening again" in sk.run("resume") and "muted" not in sk.run()
    e._set("needs parts", "pip said no")
    with pytest.raises(SkillError, match="pip said no"):
        sk.run()
