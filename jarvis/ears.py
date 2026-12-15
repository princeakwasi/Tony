"""Tony's ears: he hears his name from across the room, with no browser, no click and no Space bar.

Say "Hey Tony, what's the weather?" or just "Tony" and he answers "Yes, Sir?", listens until you stop talking, does it
and tells you the answer aloud. This runs inside Tony himself (the same program that starts with Windows), so no
dashboard tab has to be open.

How it works, all on this computer until you actually call him:
  1. the microphone is read in 30 ms blocks and cut into utterances (when someone talks, and when they stop);
  2. each utterance goes through a small speech model that runs on this computer (faster-whisper, nothing leaves it)
     just to see whether it starts with his name ("hey tony ...", "tony, ...");
  3. only when it does, the words go on: a one-breath request is sent to the accurate Whisper (Groq) and run; a bare
     "Hey Tony" is answered at once from a pre-made recording, then he records your request and does the same.
Talk that doesn't call him is dropped as soon as it has been checked: it is never stored, logged or sent anywhere.

It needs three parts (sounddevice, numpy, faster-whisper). If one is missing Tony installs it himself, once, and says so.
Settings: voice.listen in config.yaml. "Stop listening" mutes him for a while; "start listening" (or the Hey Tony switch
on the dashboard) brings him back.
"""
from __future__ import annotations

import array
import io
import logging
import math
import queue
import re
import threading
import time
import wave
from collections import deque
from pathlib import Path

log = logging.getLogger(__name__)

RATE = 16000
BLOCK_MS = 30
BLOCK = RATE * BLOCK_MS // 1000                 # samples in one block
MUTE_PHRASES = {"stop listening", "stop listening now", "go to sleep", "mute", "mute yourself"}

# what recognition makes of "hey" (it hears "hate Tony", "hi Tony"...) and of "Tony" after one
HEY_WORDS = frozenset("hey hi hello ok okay yo hay hei oh eh hate high aye he".split())
NEAR = {"tony": {"tommy", "donnie", "donny", "tone", "tonya", "tunny", "tawny", "tonia", "tonny"}}


# --------------------------------------------------------------------------------------------- the wake phrase
def _lev(a: str, b: str) -> int:
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
    return d[len(b)]


def _name_forms(name: str) -> tuple[str, set[str], set[str]]:
    n = re.sub(r"[^a-z]", "", (name or "tony").lower()) or "tony"
    exact = {n}
    if n.endswith("y"):
        stem = n[:-1]
        exact |= {stem + "i", stem + "ie", stem + "ee", stem + "ey", re.sub(r"ny$", "nny", n)}
    return n, exact, set(NEAR.get(n, ()))


def wake_parse(text: str, name: str = "Tony") -> dict | None:
    """-> {"command": ...} when the words are a call to him ("hey tony ...", "tony, ...", "... hey tony"), where command is
    what follows his name ("" = just his name), else None. His name in the middle of a sentence is not a call.
    (The dashboard page has the same rule in dashboard_hud.html: keep the two alike.)"""
    n, exact, near = _name_forms(name)
    toks = (text or "").split()
    w = [re.sub(r"[^a-z]", "", t.lower()) for t in toks]

    def like(x: str) -> bool:
        return x in exact or x in near or (len(n) >= 4 and len(x) >= 3 and _lev(x, n) <= 1)   # near miss, after "hey"

    def rest(k: int) -> str:
        return re.sub(r"^[\s,.:;!?-]+", "", " ".join(toks[k:])).strip()

    for i in range(0, min(2, len(w) - 2) + 1):
        if w[i] in HEY_WORDS and like(w[i + 1]):
            return {"command": rest(i + 2)}
    if w and w[0] in exact:
        return {"command": rest(1)}
    if len(w) == 1 and w[0] in near:                        # just "Tony", heard as "Tommy" / "Donnie": nobody else is addressed
        return {"command": ""}
    if len(w) >= 3 and w[-2] in HEY_WORDS and like(w[-1]):
        return {"command": re.sub(r"[\s,.:;!?-]+$", "", " ".join(toks[:-2])).strip()}
    return None


def strip_sources(answer: str) -> str:
    """What to read aloud: the answer without its "Sources:" list (the links stay on the screen)."""
    return re.split(r"\n\s*[*_#]*\s*(?:sources?|references?)\s*[*_]*\s*:", answer or "", maxsplit=1, flags=re.I)[0].strip()


# --------------------------------------------------------------------------------------------- the microphone
def rms(block: bytes) -> float:
    """The loudness of a block of 16-bit audio."""
    s = array.array("h")
    s.frombytes(block[: len(block) // 2 * 2])
    return math.sqrt(sum(x * x for x in s) / len(s)) if s else 0.0


class Segmenter:
    """Cuts a stream of 30 ms blocks into utterances: starts when it gets clearly louder than the room has been in the
    last few seconds, ends after `silence_ms` of quiet (a shorter 500 ms while it has been under 1.2 seconds: a bare
    "Hey Tony" is answered sooner), or after `max_s` seconds, whatever is going on."""

    def __init__(self, silence_ms: int = 700, preroll_ms: int = 300, min_ms: int = 300, max_s: float = 20,
                 min_level: float = 200.0, factor: float = 3.0):
        self.silence_blocks = max(1, silence_ms // BLOCK_MS)
        self.short_blocks = min(self.silence_blocks, 500 // BLOCK_MS)
        self.short_len = 1200 // BLOCK_MS
        self.preroll_blocks = max(1, preroll_ms // BLOCK_MS)
        self.min_blocks = max(1, min_ms // BLOCK_MS)
        self.max_blocks = int(max_s * 1000 // BLOCK_MS)
        self.min_level, self.factor = min_level, factor
        self.reset()

    def reset(self) -> None:
        self.recent: deque = deque(maxlen=100)              # the last ~3 seconds of loudness: the room's quietest moment is its floor
        self.preroll: deque = deque(maxlen=self.preroll_blocks)
        self.active: list[bytes] | None = None
        self.voiced = self.quiet = 0

    @property
    def speaking(self) -> bool:
        return self.active is not None

    def feed(self, block: bytes) -> bytes | None:
        """-> the finished utterance (16-bit PCM) when this block ends one, else None."""
        level = rms(block)
        self.recent.append(level)
        floor = min(self.recent)
        if self.active is None:
            self.preroll.append(block)
            self.voiced = self.voiced + 1 if level > max(self.min_level, floor * self.factor) else 0
            if self.voiced >= 3:                            # 90 ms of clearly louder than the room: someone is talking
                self.active, self.quiet, self.voiced = list(self.preroll), 0, 0
            return None
        self.active.append(block)
        self.quiet = 0 if level > max(self.min_level * 0.7, floor * self.factor * 0.7) else self.quiet + 1
        enough = self.short_blocks if len(self.active) - self.quiet < self.short_len else self.silence_blocks
        if self.quiet >= enough or len(self.active) >= self.max_blocks:
            out, self.active = b"".join(self.active), None
            self.preroll.clear()
            self.quiet = 0
            return out if len(out) >= self.min_blocks * BLOCK * 2 else None
        return None


def pcm_seconds(pcm: bytes) -> float:
    return len(pcm) / 2 / RATE


# --------------------------------------------------------------------------------------------- the small local model
class LocalSpotter:
    """Turns an utterance into words on this computer (faster-whisper), only to see whether it calls Tony."""

    def __init__(self, model: str = "base.en", cache: Path | str | None = None, name: str = "Tony"):
        self.model_name = model
        self.prompt = f"Hey {name}." if name else ""
        self.cache = str(Path(cache or "~/.jarvis/models").expanduser())
        self._model = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8", cpu_threads=2,
                                           download_root=self.cache)

    def text(self, pcm: bytes) -> str:
        import numpy as np
        self.load()
        audio = np.frombuffer(pcm[: 8 * RATE * 2], dtype=np.int16).astype(np.float32) / 32768.0   # a call comes first
        segs, _ = self._model.transcribe(audio, language="en", beam_size=1, temperature=0.0,
                                         condition_on_previous_text=False, without_timestamps=True,
                                         initial_prompt=self.prompt or None)    # a hint of his name: "Tony", not "Donnie"
        out = []
        for s in segs:
            if getattr(s, "no_speech_prob", 0) > 0.6 and getattr(s, "avg_logprob", 0) < -0.8:
                continue                                    # noise it made words out of
            out.append(s.text.strip())
        return " ".join(out).strip()


# --------------------------------------------------------------------------------------------- sounds he plays at once
class Player:
    """Plays short sounds straight from memory through the speakers (no program to start, so it's instant)."""

    def __init__(self, sd):
        self.sd = sd
        self._lock = threading.Lock()            # one sound at a time (a new one would cut the last one off)

    def play_wav(self, data: bytes) -> None:
        import numpy as np
        with wave.open(io.BytesIO(data)) as w:
            rate, ch, frames = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
        arr = np.frombuffer(frames, dtype=np.int16)
        with self._lock:
            self.sd.play(arr.reshape(-1, ch) if ch > 1 else arr, rate)
            self.sd.wait()

    def beep(self) -> None:
        import numpy as np
        t = np.linspace(0, 0.16, int(RATE * 0.16), endpoint=False)
        tone = (np.sin(2 * math.pi * 880 * t) * np.minimum(1, (0.16 - t) * 40) * 0.25 * 32767).astype(np.int16)
        with self._lock:
            self.sd.play(tone, RATE)
            self.sd.wait()


class Sounds:
    """The phrases he says the instant he hears you ("Yes, Sir?", "On it."), made once in his own voice and kept."""

    def __init__(self, cfg: dict, phrases: dict[str, str], player: Player | None, synth=None):
        self.cfg, self.phrases, self.player = cfg, phrases, player
        self.data: dict[str, bytes] = {}
        self._synth = synth or self._speak_to_wav

    def _speak_to_wav(self, text: str) -> bytes | None:
        import os
        import platform
        import subprocess
        import tempfile
        from jarvis import kokoro_voice, piper_voice, speech_out
        v = self.cfg.get("voice", {}) or {}
        if speech_out._prefer_kokoro(v):                    # the same voice as his replies
            data = kokoro_voice.synthesize(text, v.get("kokoro_voice"), v.get("kokoro_speed", 1.0))
            if data:
                return data
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
        try:
            made = speech_out._prefer_piper(v) and piper_voice.synthesize_wav(text, tmp, voice=v.get("piper_voice"))
            if not made:
                cmd = speech_out.build_tts_file_command(text, tmp, platform.system(), speech_out._os_engine(v.get("engine", "auto")), v)
                if cmd is None:
                    return None
                subprocess.run(cmd, timeout=60, capture_output=True)
            data = Path(tmp).read_bytes()
            wave.open(io.BytesIO(data)).close()             # only a real WAV can be played from memory
            return data
        except Exception as e:
            log.info("couldn't make the quick reply %r: %s", text, e)
            return None
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def prepare(self) -> None:
        for key, text in self.phrases.items():
            try:
                data = self._synth(text)
            except Exception:
                data = None
            if data:
                self.data[key] = data

    def play(self, key: str) -> None:
        if self.player is None:
            return
        try:
            if key in self.data:
                self.player.play_wav(self.data[key])
            else:
                self.player.beep()
        except Exception as e:
            log.info("couldn't play a sound: %s", e)


# --------------------------------------------------------------------------------------------- the ears themselves
def settings(cfg: dict) -> dict:
    v = (cfg.get("voice") or {}).get("listen") or {}
    who = str((cfg.get("user") or {}).get("address_as") or "").strip()
    ack = v.get("ack")
    return {"enabled": bool(v.get("enabled", False)),                 # on in config.yaml; off where there's no such setting
            "model": str(v.get("model") or "base.en"),
            "silence_ms": int(v.get("silence_ms", 700) or 700),
            "min_level": float(v.get("min_level", 200) or 200),
            "wait_seconds": float(v.get("wait_seconds", 7) or 7),
            "max_seconds": float(v.get("max_seconds", 20) or 20),
            "mute_minutes": float(v.get("mute_minutes", 30) or 30),
            "device": v.get("device") or None,
            "ack": "Yes, {address}?" if ack is None else str(ack),      # "" = a soft beep instead of words
            "address": who}


CURRENT: "Ears | None" = None


def current() -> "Ears | None":
    return CURRENT


class Ears:
    """The microphone side of voice.VoiceLoop (wait_for_wake / record_command / close), plus the thread that runs the loop."""

    PARTS = ("numpy", "sounddevice", "faster_whisper")

    def __init__(self, app, notify=None, exchange=None, *, sd=None, spotter=None, sounds=None, transcribe=None, speaker=None,
                 marker: Path | str | None = None):
        from jarvis.config import assistant_name
        self.app = app
        self.cfg = settings(app.cfg)
        self.name = assistant_name(app.cfg)
        self.notify = notify or (lambda text: None)
        self.exchange = exchange
        self.sd = sd
        self.spotter = spotter or LocalSpotter(self.cfg["model"], name=self.name)
        self.sounds = sounds
        self._transcribe_fn = transcribe
        self.speaker = speaker
        self.marker = Path(marker or "~/.jarvis/ears_ready").expanduser()
        self.state, self.note = "off", ""
        self.muted_until = 0.0
        self.listening = False                              # blocks are kept only while he is waiting to hear you
        self._q: "queue.Queue[bytes]" = queue.Queue()
        self._seg = Segmenter(self.cfg["silence_ms"], min_level=self.cfg["min_level"], max_s=self.cfg["max_seconds"])
        self._stream = None
        self._pending: bytes | None = None                  # a request that came in the same breath as his name
        self._ack_due = False
        self._failures = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- what the page and the skill show
    def status(self) -> dict:
        muted = self.muted_until > time.time()
        return {"active": self.state in ("listening", "busy", "muted") and not self._stop.is_set(),
                "state": "muted" if muted and self.state in ("listening", "busy") else self.state,
                "note": self.note, "muted": muted}

    def _set(self, state: str, note: str = "") -> None:
        self.state, self.note = state, note

    def mute(self, minutes: float | None = None) -> None:
        self.muted_until = time.time() + 60 * (self.cfg["mute_minutes"] if minutes is None else minutes)

    def unmute(self) -> None:
        self.muted_until = 0.0

    # ---- lifecycle
    def start(self) -> None:
        global CURRENT
        CURRENT = self
        self._thread = threading.Thread(target=self._main, daemon=True, name="ears")
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._close_stream()

    stop = close

    def _close_stream(self) -> None:
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                pass

    def _main(self) -> None:
        from jarvis.voice import VoiceError, VoiceLoop
        try:
            if not self._prepare():
                return
            loop = VoiceLoop(self.app, self, self._transcribe, self.speaker, wake_word=self.name, announce=False,
                             on_exchange=self.exchange, on_status=lambda s: None)
            while not self._stop.is_set():
                try:
                    if not loop.handle_once():
                        break
                except VoiceError as e:
                    self._set("error", str(e))
                    self._stop.wait(10)
                except Exception:
                    log.exception("the ears hit a problem")
                    self._stop.wait(3)
        finally:
            self._close_stream()
            if self.state in ("listening", "busy", "muted"):
                self._set("off")

    def _prepare(self) -> bool:
        """The parts, the small speech model and the quick replies. -> False (and says why) if he can't listen here."""
        from jarvis import parts
        first = not self.marker.exists()
        self._set("setting up", "getting my ears ready" + (" (a one-time download of a few minutes)" if first else ""))
        if self.sd is None:
            for module in self.PARTS:
                ok, why = parts.ensure_module(module, progress=lambda m: self._set("setting up", m))
                if not ok:
                    self._set("needs parts", why)
                    self.notify(f"🎙 I can't hear you through the microphone yet: {why}")
                    return False
            import sounddevice
            self.sd = sounddevice
        try:
            self.spotter.load()
        except Exception as e:
            self._set("needs parts", f"the small speech model didn't load: {e}")
            self.notify(f"🎙 I can't hear you through the microphone yet: the small speech model didn't load ({e}).")
            return False
        if self.sounds is None:
            who = self.cfg["address"]
            ack = re.sub(r",\s*\?", "?", self.cfg["ack"].replace("{address}", who)).strip()   # no name given: "Yes?"
            self.sounds = Sounds(self.app.cfg, {"ack": ack or "Yes?", "onit": "On it."}, Player(self.sd))
        if self.speaker is None:
            from jarvis.speech_out import Speaker
            self.speaker = Speaker(self.app.cfg)
        threading.Thread(target=self.sounds.prepare, daemon=True, name="ears-sounds").start()
        player = getattr(self.sounds, "player", None)
        if player is not None and hasattr(self.speaker, "player"):
            self.speaker.player = player.play_wav        # his replies play from memory too: no program to start
        try:
            from jarvis import kokoro_voice, speech_out
            if speech_out._prefer_kokoro(self.app.cfg.get("voice") or {}):
                kokoro_voice.warm()                      # load his voice now, so the first reply isn't the one that waits
        except Exception:
            log.info("couldn't warm up the voice", exc_info=True)
        self._set("listening")
        if first:
            try:
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                self.marker.write_text("1")
            except OSError:
                pass
            self.notify(f"🎙 I can hear you now, without the dashboard or the Space bar: just say \"Hey {self.name}\" "
                        f"(or only \"{self.name}\") from wherever you are. \"Stop listening\" mutes me for a while.")
        return True

    # ---- the microphone
    def _callback(self, indata, frames, time_info, status) -> None:
        if self.listening and self.muted_until <= time.time():
            self._q.put(bytes(indata))

    def _open_stream(self) -> bool:
        if self._stream is not None and not getattr(self._stream, "active", True):
            self._close_stream()                            # the microphone went away (unplugged, another app took it)
        if self._stream is not None:
            return True
        try:
            s = self.sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK,
                                       device=self.cfg["device"], callback=self._callback)
            s.start()
            self._stream = s
            if self.state == "no microphone":
                self._set("listening")
            return True
        except Exception as e:
            self._set("no microphone", f"{e}"[:200])
            return False

    def _flush(self) -> None:
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        self._seg.reset()

    def _listen(self, first_wait: float | None = None) -> bytes | None:
        """The next utterance (16-bit PCM). With first_wait: b"" if nobody starts talking within that many seconds.
        None when he is shutting down."""
        t0 = time.monotonic()
        while not self._stop.is_set():
            if not self._open_stream():
                self._stop.wait(10)
                continue
            if self.muted_until > time.time():
                self._flush()
                self._stop.wait(0.3)
                continue
            try:
                block = self._q.get(timeout=0.1)
            except queue.Empty:
                if first_wait is not None and not self._seg.speaking and time.monotonic() - t0 > first_wait:
                    return b""
                continue
            if self._q.qsize() > 300:                       # nine seconds behind (the speech model can't keep up): catch up
                self._flush()
                continue
            seg = self._seg.feed(block)
            if seg:
                return seg
            if first_wait is not None and not self._seg.speaking and time.monotonic() - t0 > first_wait:
                return b""
        return None

    # ---- VoiceEngine (see voice.VoiceLoop)
    def wait_for_wake(self) -> bool:
        self._pending, self._ack_due = None, False
        self._flush()
        self.listening = True
        if self.state == "busy":
            self._set("listening")
        try:
            while not self._stop.is_set():
                pcm = self._listen()
                if pcm is None:
                    return False
                if not pcm:
                    continue
                try:
                    text = self.spotter.text(pcm)
                    self._failures = 0
                except Exception as e:
                    self._failures += 1
                    log.warning("the small speech model failed: %s", e)
                    if self._failures >= 5:
                        self._set("error", f"the small speech model keeps failing: {e}"[:200])
                        self._stop.wait(30)
                    continue
                call = wake_parse(text, self.name)
                if not call:
                    continue
                if call["command"]:
                    self._pending = pcm
                else:
                    self._ack_due = True
                self._set("busy")
                return True
            return False
        finally:
            self.listening = False

    def record_command(self) -> bytes:
        if self._pending is not None:
            pcm, self._pending = self._pending, None
            return pcm_to_wav_bytes(pcm)
        if self._ack_due:
            self._ack_due = False
            if self.sounds and self.cfg["ack"] != "":
                self.sounds.play("ack")
        self._flush()
        self.listening = True
        try:
            pcm = self._listen(first_wait=self.cfg["wait_seconds"])
        finally:
            self.listening = False
        return pcm_to_wav_bytes(pcm) if pcm else b""

    def clean_text(self, text: str) -> str:
        call = wake_parse(text, self.name)
        return call["command"] if call else text

    def on_working(self) -> None:
        """The request is taking a moment: say so, once, so it isn't silence."""
        if self.sounds:
            threading.Thread(target=self.sounds.play, args=("onit",), daemon=True, name="ears-onit").start()

    def on_mute(self) -> str:
        self.mute()
        return (f"Okay, I'll stop listening for {self.cfg['mute_minutes']:.0f} minutes. Say \"start listening\" to me on "
                "Telegram, or click the Hey Tony switch on the dashboard, to bring me back sooner.")

    def _transcribe(self, wav: bytes, name: str) -> str:
        """The accurate Whisper in the cloud for what he was asked; the small local one if that can't be reached."""
        from jarvis import speech
        if self._transcribe_fn:
            return self._transcribe_fn(wav, name)
        try:
            return speech.transcribe(wav, name, self.app.cfg, timeout=25, allow_local=False)
        except Exception as e:
            log.info("cloud transcription failed (%s): using the local model", e)
            with wave.open(io.BytesIO(wav)) as w:
                return self.spotter.text(w.readframes(w.getnframes()))


def pcm_to_wav_bytes(pcm: bytes) -> bytes:
    from jarvis.voice import pcm_to_wav
    return pcm_to_wav(pcm, RATE)


def start(app, notify=None, exchange=None) -> "Ears | None":
    """Start listening if voice.listen.enabled (config.yaml). Never raises: if he can't listen, he says why."""
    global CURRENT
    try:
        if not settings(app.cfg)["enabled"]:
            return None
        ears = Ears(app, notify, exchange)
        ears.start()
        app.ears = ears
        return ears
    except Exception:
        log.exception("couldn't start the ears")
        return None


def stop() -> None:
    global CURRENT
    if CURRENT is not None:
        CURRENT.close()
        CURRENT = None
