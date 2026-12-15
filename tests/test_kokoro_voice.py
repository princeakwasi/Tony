"""Kokoro, his natural voice (jarvis/kokoro_voice.py), and saying a reply a sentence at a time (jarvis/speech_out.py):
the first sentence plays while the next is made, and whatever Kokoro can't say falls to Piper, then the computer's voice."""
import io
import threading
import time
import types
import wave

import numpy as np
import pytest

from jarvis import kokoro_voice, speech_out as so


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(kokoro_voice, "_engine", None)
    monkeypatch.setattr(kokoro_voice, "_failed_at", 0.0)


def wav_of(n=2400, rate=24000):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate), w.writeframes(b"\x01\x00" * n)
    return b.getvalue()


def test_the_reply_is_cut_into_a_short_first_piece_and_whole_sentences():
    assert so.split_chunks("") == []
    assert so.split_chunks("Done.") == ["Done."]
    text = "It is 27 degrees in Kumasi. Light rain later. " + "Take an umbrella with you today, Sir. " * 10
    chunks = so.split_chunks(text)
    assert chunks[0] == "It is 27 degrees in Kumasi."                       # short first piece: speech starts at once
    assert all(len(c) <= 300 for c in chunks[1:]) and " ".join(chunks).replace("  ", " ") == " ".join(text.split())
    long = "word " * 60 + "end."                                              # one huge sentence is cut at a space
    first, *rest = so.split_chunks(long)
    assert 30 < len(first) <= 91 and rest


def test_a_voice_that_is_there_makes_wav_bytes():
    class Fake:
        def create(self, text, voice, speed, lang):
            self.args = (text, voice, speed, lang)
            return np.array([0.0, 0.5, -0.5, 2.0], dtype=np.float32), 24000
    kokoro_voice._engine = fake = Fake()
    data = kokoro_voice.synthesize("Yes, Sir?", "bm_george", 1.1)
    w = wave.open(io.BytesIO(data))
    assert w.getframerate() == 24000 and w.getnchannels() == 1 and w.getnframes() == 4
    assert fake.args == ("Yes, Sir?", "bm_george", 1.1, "en-gb")
    assert kokoro_voice.lang_for("am_michael") == "en-us" and kokoro_voice.ready_fast()


def test_when_it_cannot_be_set_up_it_says_none_and_does_not_retry_at_once(tmp_path):
    tries = []

    def boom(url, dest):
        tries.append(url)
        raise OSError("no internet")
    assert kokoro_voice._load(tmp_path, download=boom, ensure_part=lambda: None) is None
    assert kokoro_voice._load(tmp_path, download=boom, ensure_part=lambda: None) is None
    assert len(tries) == 1                                                    # not hammered
    assert kokoro_voice.synthesize("hi", cache=tmp_path) is None and not kokoro_voice.ready_fast(tmp_path)


def test_the_first_sentence_plays_while_the_next_is_being_made(monkeypatch):
    log, gate = [], threading.Event()

    def synth(text, voice=None, speed=1.0, cache=None):
        if text.startswith("Second"):
            assert gate.wait(5)                                              # can't be finished until the first is playing
        log.append(("made", text))
        return wav_of()
    monkeypatch.setattr(kokoro_voice, "synthesize", synth)
    monkeypatch.setattr(kokoro_voice, "ready_fast", lambda cache=None: True)

    def play(data):
        log.append(("playing",))
        gate.set()
        time.sleep(0.1)
    rest = so._speak_kokoro("First one. Second one.", "Linux", {}, None, play)
    assert rest == "" and [x[0] for x in log].count("playing") == 2
    assert log.index(("playing",)) < log.index(("made", "Second one."))      # no waiting for the whole reply to be made


def test_a_chunk_that_cant_be_made_leaves_the_rest_for_another_voice(monkeypatch):
    monkeypatch.setattr(kokoro_voice, "ready_fast", lambda cache=None: True)
    monkeypatch.setattr(kokoro_voice, "synthesize", lambda text, *a, **k: None if text.startswith("Two") else wav_of())
    played = []
    rest = so._speak_kokoro("One. Two. Three.", "Linux", {}, None, played.append)
    assert len(played) == 1 and rest == "Two. Three."


def test_if_it_still_needs_a_download_he_says_this_one_the_old_way_and_gets_it_ready(monkeypatch):
    warmed = []
    monkeypatch.setattr(kokoro_voice, "ready_fast", lambda cache=None: False)
    monkeypatch.setattr(kokoro_voice, "warm", lambda cache=None: warmed.append(1))
    assert so._speak_kokoro("Hello there.", "Linux", {}, None, lambda d: None) == "Hello there." and warmed


def test_playing_from_memory_falls_back_to_the_system_player(monkeypatch):
    ran = []
    monkeypatch.setattr(so, "_wav_player", lambda path, system: ["play", path])

    def bad(data):
        raise RuntimeError("no sound device")
    so._play_wav_bytes(wav_of(), "Linux", lambda cmd, **k: ran.append(cmd), bad)
    assert ran and ran[0][0] == "play"


def test_the_speaker_goes_kokoro_then_piper_then_the_computers_voice(monkeypatch):
    from jarvis import piper_voice
    ran, played = [], []
    cfg = {"voice": {"speak": True, "engine": "kokoro"}}
    sp = so.Speaker(cfg, run=lambda cmd, **k: ran.append(cmd), system="Linux")
    sp.player = played.append
    monkeypatch.setattr(kokoro_voice, "ready_fast", lambda cache=None: True)
    monkeypatch.setattr(kokoro_voice, "synthesize", lambda text, *a, **k: wav_of())
    sp.say_blocking("All good, Sir.")                                         # Kokoro, from memory: no program started
    assert len(played) == 1 and not ran
    monkeypatch.setattr(kokoro_voice, "synthesize", lambda text, *a, **k: None)
    monkeypatch.setattr(piper_voice, "synthesize_wav", lambda text, out, **k: open(out, "wb").write(wav_of()) and True)
    monkeypatch.setattr(so, "_wav_player", lambda path, system: ["aplay", path])
    sp.say_blocking("All good, Sir.")                                         # Kokoro can't: Piper takes over
    assert ran and ran[-1][0] == "aplay"
    monkeypatch.setattr(piper_voice, "synthesize_wav", lambda *a, **k: False)
    ran.clear()
    monkeypatch.setattr(so, "build_command", lambda text, system, engine, voice: ["espeak", text])
    sp.say_blocking("All good, Sir.")                                         # neither: the computer's own voice
    assert ran == [["espeak", "All good, Sir."]]


def test_piper_only_setups_are_unchanged():
    assert so._prefer_kokoro({"engine": "piper"}) is False and so._prefer_kokoro({}) is False
    assert so._os_engine("kokoro") == "auto"
