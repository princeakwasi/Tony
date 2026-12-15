"""Text-to-speech so Tony can talk back.

Three kinds of voice:
  - Kokoro (voice.engine = kokoro): a natural neural voice that runs inside Tony (jarvis/kokoro_voice.py): loaded once,
    spoken a sentence at a time (the first sentence plays while the next is being made). Falls back to Piper.
  - Piper (voice.engine = piper): a natural, offline neural voice (en_US-ryan-medium — the Jarvis voice). Set up
    automatically on first use (see jarvis/piper_voice.py). This is the default.
  - the computer's own built-in voice (macOS `say`, Windows SAPI via PowerShell, Linux espeak-ng/espeak): free,
    offline, no downloads. Used when voice.engine names an OS, and as the automatic fallback whenever Piper can't
    be set up on this machine, so Tony never goes silent.

Speech is cleaned (code and links stripped, length capped) and spoken on a background queue so replies don't
overlap and the prompt stays responsive. The web dashboard speaks in the browser instead (Web Speech API); this
module is for the terminal machine and Telegram voice notes.
"""
from __future__ import annotations

import logging
import platform
import queue
import re
import shutil
import subprocess
import threading

log = logging.getLogger(__name__)

_CODE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`[^`]*`")
_URL = re.compile(r"https?://\S+")
_MD = re.compile(r"[*_#>|]")


def spoken_name(text: str, name: str | None) -> str:
    """The program is still called `jarvis` internally (commands like `jarvis set`); when speaking, say the assistant's
    own name instead so the voice never says "Jarvis" for Tony."""
    if not name or name.lower() == "jarvis":
        return text
    return re.sub(r"\bjarvis\b", name, text, flags=re.I)


def clean_for_speech(text: str, max_chars: int = 600, name: str | None = None) -> str:
    """Make a reply speakable: drop code blocks, turn links into 'a link', strip markdown, cap the length."""
    t = _CODE.sub(" (code) ", spoken_name(text or "", name))
    t = _INLINE.sub(lambda m: m.group(0).strip("`"), t)
    t = _URL.sub("a link", t)
    t = _MD.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > max_chars:
        cut = t[:max_chars]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = (cut[: end + 1] if end > max_chars // 2 else cut).rstrip() + " …"
    return t


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _pitch_word(pitch: float) -> str:
    return "x-low" if pitch <= 0.7 else "low" if pitch < 0.95 else "x-high" if pitch >= 1.3 else "high" if pitch > 1.05 else ""


def _windows_script(text: str, voice: dict, out_path: str | None = None) -> str:
    """PowerShell for Windows' built-in voices: pick a voice by name or gender, set speed, lower/raise pitch with SSML."""
    name = str(voice.get("os_voice") or "").strip()
    gender = str(voice.get("gender") or "").strip().lower()
    pitch, rate = float(voice.get("pitch", 1.0) or 1.0), float(voice.get("rate", 1.0) or 1.0)
    parts = ["Add-Type -AssemblyName System.Speech", "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer"]
    if name:
        parts.append(f"try {{ $s.SelectVoice({_ps_quote(name)}) }} catch {{}}")
    elif gender in ("male", "female"):
        parts.append(f"try {{ $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::{gender.title()}) }} catch {{}}")
    r = max(-10, min(10, int(round((rate - 1) * 10))))
    if r:
        parts.append(f"$s.Rate={r}")
    if out_path:
        parts.append(f"$s.SetOutputToWaveFile({_ps_quote(out_path)})")
    word = _pitch_word(pitch)
    if word:
        parts.append(f"$t={_ps_quote(text)}; $x=\"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' "
                     f"xml:lang='en-US'><prosody pitch='{word}'>\"+[Security.SecurityElement]::Escape($t)+'</prosody></speak>'; "
                     "try { $s.SpeakSsml($x) } catch { $s.Speak($t) }")
    else:
        parts.append(f"$s.Speak({_ps_quote(text)})")
    if out_path:
        parts.append("$s.Dispose()")
    return "; ".join(parts)


def _say_args(voice: dict) -> list[str]:
    args = []
    if str(voice.get("os_voice") or "").strip():
        args += ["-v", str(voice["os_voice"]).strip()]
    rate = float(voice.get("rate", 1.0) or 1.0)
    if abs(rate - 1) > 0.01:
        args += ["-r", str(int(175 * rate))]
    return args


def _espeak_args(voice: dict) -> list[str]:
    if not voice:
        return []
    gender = str(voice.get("gender") or "").lower()
    args = ["-v", "en+f3" if gender == "female" else "en+m3"] if gender in ("male", "female") else []
    pitch, rate = float(voice.get("pitch", 1.0) or 1.0), float(voice.get("rate", 1.0) or 1.0)
    if abs(pitch - 1) > 0.01:
        args += ["-p", str(max(0, min(99, int(50 * pitch))))]
    if abs(rate - 1) > 0.01:
        args += ["-s", str(int(175 * rate))]
    return args


def build_command(text: str, system: str, engine: str = "auto", voice: dict | None = None) -> list[str] | None:
    """The argv to speak `text` on this OS, or None if no built-in voice is available. `voice` is the config's
    voice section (os_voice, gender, pitch, rate)."""
    voice = voice or {}
    eng = engine if engine != "auto" else {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(system, "")
    if eng == "macos":
        return ["say", *_say_args(voice), text]
    if eng == "windows":
        return ["powershell", "-NoProfile", "-Command", _windows_script(text, voice)]
    if eng == "linux":
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        return [exe, *_espeak_args(voice), text] if exe else None
    return None


def build_tts_file_command(text: str, out_path: str, system: str, engine: str = "auto",
                           voice: dict | None = None) -> list[str] | None:
    """argv to synthesize `text` into an audio file (AIFF on macOS, WAV elsewhere), or None if unavailable."""
    voice = voice or {}
    eng = engine if engine != "auto" else {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(system, "")
    if eng == "macos":
        return ["say", *_say_args(voice), "-o", out_path, text]
    if eng == "windows":
        return ["powershell", "-NoProfile", "-Command", _windows_script(text, voice, out_path)]
    if eng == "linux":
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        return [exe, *_espeak_args(voice), "-w", out_path, text] if exe else None
    return None


def _prefer_piper(voice: dict | None) -> bool:
    """True when the configured voice is the Piper (neural) voice rather than the computer's built-in one."""
    return str((voice or {}).get("engine", "auto")).lower() == "piper"


def _os_engine(engine: str) -> str:
    """The built-in-voice engine to fall back to: 'kokoro', 'piper' and 'auto' all mean 'this OS's own voice'."""
    e = str(engine or "auto").lower()
    return "auto" if e in ("auto", "piper", "kokoro") else e


def _wav_player(path: str, system: str) -> list[str] | None:
    """argv to play a WAV file on this OS (for the Piper voice), or None if no player is available."""
    if system == "Darwin":
        return ["afplay", path]
    if system == "Windows":
        return ["powershell", "-NoProfile", "-Command",
                f"(New-Object Media.SoundPlayer {_ps_quote(path)}).PlaySync()"]
    exe = shutil.which("paplay") or shutil.which("aplay") or shutil.which("ffplay")
    if not exe:
        return None
    if exe.endswith("ffplay"):
        return [exe, "-nodisp", "-autoexit", "-loglevel", "quiet", path]
    return [exe, path]


def _prefer_kokoro(voice: dict | None) -> bool:
    return str((voice or {}).get("engine", "auto")).lower() == "kokoro"


def split_chunks(text: str, first_max: int = 90, max_chars: int = 260) -> list[str]:
    """The reply in pieces to say one after another: a short first piece (so speech starts at once), then whole
    sentences grouped up to max_chars."""
    sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", text or "") if x.strip()]
    if not sentences:
        return []
    first = sentences[0]
    rest = sentences[1:]
    if len(first) > first_max:                             # one long sentence: cut it at a comma or a space
        cut = max(first.rfind(", ", 0, first_max), first.rfind(" ", 0, first_max))
        if cut > 30:
            first, rest = first[:cut + 1].strip(), [first[cut + 1:].strip()] + rest
    out, cur = [first], ""
    for x in rest:
        if cur and len(cur) + 1 + len(x) > max_chars:
            out.append(cur)
            cur = x
        else:
            cur = f"{cur} {x}".strip()
    if cur:
        out.append(cur)
    return out


def _play_wav_bytes(data: bytes, system: str, run, player=None) -> None:
    """Play WAV bytes: straight from memory through the speakers if a player is given (no program to start), else via a
    temp file and the operating system's player."""
    import os
    import tempfile
    if player is not None:
        try:
            player(data)
            return
        except Exception as e:
            log.info("couldn't play from memory (%s): using the system player", e)
    path = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
    try:
        with open(path, "wb") as f:
            f.write(data)
        cmd = _wav_player(path, system)
        if cmd is None:
            raise OSError("no WAV player here")
        run(cmd, timeout=120, capture_output=True)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _speak_kokoro(text: str, system: str, voice: dict, run, player=None) -> str:
    """Say `text` with Kokoro, one chunk at a time, making the next chunk while the last is playing.
    -> the part that was NOT spoken ("" = all of it), for the caller to say another way."""
    from jarvis import kokoro_voice
    chunks = split_chunks(text)
    if not chunks:
        return ""
    if not kokoro_voice.ready_fast():          # a download or an install is due: do it in the background, say this one the old way
        kokoro_voice.warm()
        return text
    v = voice or {}
    todo: "queue.Queue" = queue.Queue(maxsize=2)

    def make() -> None:
        for c in chunks:
            todo.put((c, kokoro_voice.synthesize(c, v.get("kokoro_voice"), v.get("kokoro_speed", 1.0))))
        todo.put(None)
    threading.Thread(target=make, daemon=True, name="kokoro-make").start()
    spoken = 0
    while True:
        item = todo.get()
        if item is None:
            return ""
        chunk, wav = item
        if wav is None:                                   # it can't be made: the rest goes another way
            while todo.get() is not None:                  # let the maker finish (it ends by itself)
                pass
            return " ".join(chunks[spoken:])
        try:
            _play_wav_bytes(wav, system, run, player)
        except Exception as e:
            log.warning("kokoro: couldn't play (%s)", e)
            while todo.get() is not None:
                pass
            return " ".join(chunks[spoken:])
        spoken += 1


def _speak_with_piper(text: str, system: str, voice: dict, run) -> bool:
    """Say `text` aloud with the Piper voice: synthesize to a temp WAV and play it. -> True if spoken, False to fall
    back to the OS voice (Piper not set up here, or no WAV player)."""
    import os
    import tempfile
    try:
        from jarvis import piper_voice
    except Exception:
        return False
    wav = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
    try:
        if not piper_voice.synthesize_wav(text, wav, voice=(voice or {}).get("piper_voice"), run=run):
            return False
        player = _wav_player(wav, system)
        if player is None:
            return False
        run(player, timeout=120, capture_output=True)
        return True
    except Exception as e:
        log.warning("piper speech failed, using the computer's own voice instead: %s", e)
        return False
    finally:
        try:
            os.unlink(wav)
        except OSError:
            pass


def to_voice_ogg(text: str, out_ogg: str, system: str | None = None, engine: str = "auto",
                 max_chars: int = 600, run=subprocess.run, voice: dict | None = None, name: str | None = None) -> bool:
    """Synthesize speech to an OGG/Opus file Telegram can play. Uses the Piper voice when configured, else the OS
    voice. Needs ffmpeg and a working voice; returns False if either is missing (the caller then just sends text)."""
    import os
    import tempfile

    if not shutil.which("ffmpeg"):
        return False
    system = system or platform.system()
    spoken = clean_for_speech(text, max_chars, name)
    if not spoken:
        return False
    voice = voice or {}
    prefer = str(engine or "auto").lower() == "piper" or _prefer_piper(voice)
    ext = ".wav" if prefer else (".aiff" if system == "Darwin" else ".wav")
    raw = tempfile.NamedTemporaryFile(suffix=ext, delete=False).name
    try:
        made = False
        if prefer:
            try:
                from jarvis import piper_voice
                made = piper_voice.synthesize_wav(spoken, raw, voice=voice.get("piper_voice"), run=run)
            except Exception:
                made = False
        if not made:                                    # no Piper (or it wasn't asked for): the OS voice
            cmd = build_tts_file_command(spoken, raw, system, _os_engine(engine), voice)
            if cmd is None:
                return False
            run(cmd, timeout=120, capture_output=True)
        if not os.path.exists(raw) or os.path.getsize(raw) == 0:
            return False
        run(["ffmpeg", "-y", "-i", raw, "-c:a", "libopus", "-b:a", "32k", out_ogg], timeout=120, capture_output=True)
        return os.path.exists(out_ogg) and os.path.getsize(out_ogg) > 0
    except Exception as e:
        log.warning("voice-note synthesis failed: %s", e)
        return False
    finally:
        try:
            os.unlink(raw)
        except OSError:
            pass


class Speaker:
    """Serializes speech on one worker thread. Reads `voice` config live, so a /speak toggle takes effect at once."""

    def __init__(self, cfg: dict, run=subprocess.run, system: str | None = None):
        self.cfg = cfg
        self._run = run
        self._system = system or platform.system()
        self._q: "queue.Queue[str | None]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.player = None        # bytes of a WAV -> played from memory (set by the ears: no program to start)

    def _v(self) -> dict:
        return self.cfg.get("voice", {}) or {}

    def _name(self) -> str:
        from jarvis.config import assistant_name
        return assistant_name(self.cfg)

    @property
    def enabled(self) -> bool:
        return bool(self._v().get("speak")) and self._v().get("engine", "auto") != "off"

    def speak(self, text: str) -> None:
        if not self.enabled:
            return
        spoken = clean_for_speech(text, int(self._v().get("max_chars", 600)), self._name())
        if spoken:
            self._ensure()
            self._q.put(spoken)

    def _ensure(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="speaker")
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            text = self._q.get()
            if text is None:
                break
            try:   # nothing here may stop the speaker thread, or Tony goes quiet until restarted
                self._say(text)
            except Exception as e:  # missing binary, timeout, bad voice settings
                log.warning("speech failed: %s", e)

    def _say(self, text: str) -> None:
        """Kokoro, else Piper, else the computer's own voice (each takes over whatever the one before couldn't say)."""
        v = self._v()
        rest = text
        if _prefer_kokoro(v):
            rest = _speak_kokoro(rest, self._system, v, self._run, self.player)
        if rest and (_prefer_piper(v) or _prefer_kokoro(v)) and _speak_with_piper(rest, self._system, v, self._run):
            return
        if not rest:
            return
        cmd = build_command(rest, self._system, _os_engine(v.get("engine", "auto")), v)
        if cmd is None:
            log.warning("no text-to-speech voice available on %s (try espeak-ng on Linux)", self._system)
            return
        self._run(cmd, timeout=120, capture_output=True)

    def say_blocking(self, text: str) -> None:
        """Speak now and wait for it to finish — used by the voice loop so Tony doesn't talk over its own mic.
        Ignores the speak toggle (voice mode always speaks)."""
        spoken = clean_for_speech(text, int(self._v().get("max_chars", 600)), self._name())
        if not spoken:
            return
        try:
            self._say(spoken)
        except Exception as e:
            log.warning("speech failed: %s", e)

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
