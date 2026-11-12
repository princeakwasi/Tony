"""Text-to-speech so Tony can talk back, using each OS's built-in voice — free, offline, no downloads:
macOS `say`, Windows SAPI via PowerShell, Linux espeak-ng/espeak. Speech is cleaned (code and links stripped,
length capped) and spoken on a background queue so replies don't overlap and the prompt stays responsive.

The web dashboard speaks in the browser instead (Web Speech API); this module is for the terminal machine.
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


def to_voice_ogg(text: str, out_ogg: str, system: str | None = None, engine: str = "auto",
                 max_chars: int = 600, run=subprocess.run, voice: dict | None = None, name: str | None = None) -> bool:
    """Synthesize speech to an OGG/Opus file Telegram can play. Needs ffmpeg and an OS voice; returns False if either
    is missing (the caller then just sends text)."""
    import os
    import tempfile

    if not shutil.which("ffmpeg"):
        return False
    system = system or platform.system()
    spoken = clean_for_speech(text, max_chars, name)
    if not spoken:
        return False
    ext = ".aiff" if system == "Darwin" else ".wav"
    raw = tempfile.NamedTemporaryFile(suffix=ext, delete=False).name
    try:
        cmd = build_tts_file_command(spoken, raw, system, engine, voice)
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
                cmd = build_command(text, self._system, self._v().get("engine", "auto"), self._v())
                if cmd is None:
                    log.warning("no text-to-speech voice available on %s (try espeak-ng on Linux)", self._system)
                    continue
                self._run(cmd, timeout=120, capture_output=True)
            except Exception as e:  # missing binary, timeout, bad voice settings
                log.warning("speech failed: %s", e)

    def say_blocking(self, text: str) -> None:
        """Speak now and wait for it to finish — used by the voice loop so Tony doesn't talk over its own mic.
        Ignores the speak toggle (voice mode always speaks)."""
        spoken = clean_for_speech(text, int(self._v().get("max_chars", 600)), self._name())
        if not spoken:
            return
        cmd = build_command(spoken, self._system, self._v().get("engine", "auto"), self._v())
        if cmd is None:
            return
        try:
            self._run(cmd, timeout=120, capture_output=True)
        except Exception as e:
            log.warning("speech failed: %s", e)

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
