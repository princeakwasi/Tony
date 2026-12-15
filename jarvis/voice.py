"""Hands-free voice: say the wake word ("Tony"), speak a command, Tony transcribes it, runs the turn, and speaks
the answer — then listens again. Optional, enabled with `pip install -e '.[voice]'`.

The loop's logic is engine-agnostic and unit-tested with a fake engine. The real microphone + wake-word model
(MicEngine) can only run on a machine with audio, so it's imported lazily and best-effort.
"""
from __future__ import annotations

import io
import logging
import wave
from typing import Callable, Protocol

from jarvis import channels

log = logging.getLogger(__name__)
STOP_PHRASES = {"stop listening", "go to sleep", "stop listening now", "sleep", "that is all", "nevermind", "never mind",
                "mute", "mute yourself"}
MUTE_PHRASES = {"stop listening", "stop listening now", "go to sleep", "mute", "mute yourself"}   # these also silence the ears


class VoiceError(RuntimeError):
    pass


class VoiceEngine(Protocol):
    def wait_for_wake(self) -> bool: ...   # block until the wake word; False means "exit the loop"
    def record_command(self) -> bytes: ...  # WAV bytes of what the user said (until silence)
    def close(self) -> None: ...


class VoiceChannel:
    """Approvals and questions answered out loud while in voice mode."""

    def __init__(self, loop: "VoiceLoop"):
        self.loop = loop

    def confirm(self, desc: str) -> bool:
        from jarvis.integrations.telegram import parse_yes_no

        self.loop.say(f"{self.loop.name} wants to {desc}. Say yes or no.")
        verdict = parse_yes_no(self.loop.listen_phrase() or "")
        if verdict is None:
            self.loop.say("I need a clear yes or no.")
            verdict = parse_yes_no(self.loop.listen_phrase() or "")
        return verdict is True

    def ask(self, question: str, options: list[str]) -> str | None:
        self.loop.say(question + (f" Options: {', '.join(options)}." if options else ""))
        return self.loop.listen_phrase()


def pcm_to_wav(frames: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


class VoiceLoop:
    def __init__(self, app, engine: VoiceEngine, transcribe: Callable[[bytes, str], str], speaker,
                 wake_word: str = "Tony", on_status: Callable[[str], None] | None = None, announce: bool = True,
                 on_exchange: Callable[[str, str], None] | None = None):
        self.app = app
        self.engine = engine
        self.transcribe = transcribe
        self.speaker = speaker
        self.wake_word = wake_word
        from jarvis.config import assistant_name
        self.name = assistant_name(app.cfg)
        self.on_status = on_status or (lambda s: None)
        self.announce = announce            # say "<name> online." when the loop starts (not every time he starts with Windows)
        self.on_exchange = on_exchange      # (what you said, what he answered): the dashboard shows it

    def say(self, text: str) -> None:
        self.speaker.say_blocking(text)

    def listen_phrase(self) -> str:
        try:
            wav = self.engine.record_command()
            if not wav:
                return ""
            return self._clean((self.transcribe(wav, "reply.wav") or "").strip())
        except Exception:
            return ""

    def _clean(self, text: str) -> str:
        """The engine may know of words that aren't the request itself (his own name, said again)."""
        fn = getattr(self.engine, "clean_text", None)
        return (fn(text) if fn else text).strip()

    def handle_once(self) -> bool:
        """One wake→command→answer cycle. Returns False to end the loop."""
        from jarvis.llm.router import AllProvidersFailed

        if not self.engine.wait_for_wake():
            return False
        self.on_status("listening")
        try:
            wav = self.engine.record_command()
        except VoiceError as e:
            self.on_status(f"(mic error: {e})")
            return True
        if not wav:                         # he asked and nobody answered: nothing more to say
            return True
        try:
            text = self._clean((self.transcribe(wav, "command.wav") or "").strip())
        except Exception as e:
            self.say("I couldn't understand that.")
            self.on_status(f"(transcription failed: {e})")
            return True
        if not text:
            self.say("I didn't catch that.")
            return True
        self.on_status(f"heard: {text}")
        said = text.lower().strip(" .!?,")
        if said in STOP_PHRASES:
            mute = getattr(self.engine, "on_mute", None)
            self.say(mute() if mute and said in MUTE_PHRASES else "Okay, going quiet.")
            return True
        channels.use(VoiceChannel(self))
        working = getattr(self.engine, "on_working", None)
        told = []

        def progress(_msg: str) -> None:    # the first thing he does for you: "On it." so it isn't silence
            if working and not told:
                told.append(1)
                working()
        try:
            with self.app.lock:
                answer = self.app.agent.run(text, progress=progress)
        except AllProvidersFailed:
            answer = "I can't reach any model right now."
        except Exception as e:  # pragma: no cover - defensive
            log.exception("voice turn failed")
            answer = f"Something went wrong: {type(e).__name__}."
        from jarvis.ears import strip_sources
        self.say(strip_sources(answer) or answer)    # the links stay on the screen, not read out
        if self.on_exchange:
            try:
                self.on_exchange(text, answer)
            except Exception:  # pragma: no cover - defensive
                log.exception("showing the voice exchange failed")
        return True

    def run(self) -> None:
        self.on_status(f'Listening for "{self.wake_word}"… (Ctrl-C to stop)')
        if self.announce:
            self.say(f"{self.name} online.")
        try:
            while self.handle_once():
                self.on_status(f'Listening for "{self.wake_word}"…')
        finally:
            self.engine.close()


class MicEngine:
    """Real microphone + wake-word detection (openWakeWord) + silence-stopped recording. Audio-only; untested here."""

    def __init__(self, cfg: dict):
        v = cfg.get("voice", {}).get("wake", {})
        self.rate = int(v.get("sample_rate", 16000))
        self.word = v.get("word", "hey jarvis")       # an openWakeWord built-in model name
        self.threshold = float(v.get("sensitivity", 0.5))
        self.silence_ms = int(v.get("silence_ms", 900))
        self.max_seconds = int(v.get("max_seconds", 15))
        self.device = v.get("device")
        self._sd = None
        self._model = None
        self._stop = False

    def _ensure(self):
        if self._sd is not None:
            return
        try:
            import numpy  # noqa: F401
            import sounddevice as sd
            from openwakeword.model import Model
        except Exception as e:
            raise VoiceError("voice extras not installed — run: pip install -e '.[voice]' "
                             "and (first time) python -c \"import openwakeword.utils; openwakeword.utils.download_models()\"") from e
        self._sd = sd
        try:
            self._model = Model(wakeword_models=[self.word]) if self.word else Model()
        except Exception as e:
            raise VoiceError(f"couldn't load wake-word model '{self.word}': {e}") from e

    def wait_for_wake(self) -> bool:
        self._ensure()
        import numpy as np

        block = int(self.rate * 0.08)
        with self._sd.InputStream(samplerate=self.rate, channels=1, dtype="int16", device=self.device) as stream:
            while not self._stop:
                data, _ = stream.read(block)
                scores = self._model.predict(np.frombuffer(data, dtype=np.int16))
                if any(s >= self.threshold for s in scores.values()):
                    return True
        return False

    def record_command(self) -> bytes:
        self._ensure()
        import numpy as np

        block = int(self.rate * 0.03)
        silence_blocks = max(1, self.silence_ms // 30)
        frames, quiet, spoke, count = [], 0, False, 0
        limit = self.max_seconds * self.rate // block
        with self._sd.InputStream(samplerate=self.rate, channels=1, dtype="int16", device=self.device) as stream:
            while count < limit:
                data, _ = stream.read(block)
                frames.append(bytes(data))
                energy = np.abs(np.frombuffer(data, dtype=np.int16)).mean()
                if energy > 500:
                    spoke, quiet = True, 0
                elif spoke:
                    quiet += 1
                    if quiet >= silence_blocks:
                        break
                count += 1
        return pcm_to_wav(b"".join(frames), self.rate)

    def close(self) -> None:
        self._stop = True


def run_service(app) -> int:
    from jarvis.runtime import Runtime
    from jarvis.speech import transcribe
    from jarvis.speech_out import Speaker

    speaker = Speaker(app.cfg)
    engine = MicEngine(app.cfg)
    word = app.cfg.get("voice", {}).get("wake", {}).get("word", "hey jarvis")
    loop = VoiceLoop(app, engine, lambda a, n: transcribe(a, n, app.cfg), speaker, wake_word=word, on_status=print)
    rt = Runtime(app, [])
    from jarvis.app import warm_up
    warm_up(app)
    rt.start()
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    finally:
        rt.stop()
        speaker.stop()
        from jarvis.app import close_browser
        close_browser(app)
        app.agent.end_current_session()
    return 0
