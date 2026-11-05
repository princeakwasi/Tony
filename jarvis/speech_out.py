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


def clean_for_speech(text: str, max_chars: int = 600) -> str:
    """Make a reply speakable: drop code blocks, turn links into 'a link', strip markdown, cap the length."""
    t = _CODE.sub(" (code) ", text or "")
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


def build_command(text: str, system: str, engine: str = "auto") -> list[str] | None:
    """The argv to speak `text` on this OS, or None if no built-in voice is available."""
    eng = engine if engine != "auto" else {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(system, "")
    if eng == "macos":
        return ["say", text]
    if eng == "windows":
        script = ("Add-Type -AssemblyName System.Speech; "
                  f"(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak({_ps_quote(text)})")
        return ["powershell", "-NoProfile", "-Command", script]
    if eng == "linux":
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        return [exe, text] if exe else None
    return None


def build_tts_file_command(text: str, out_path: str, system: str, engine: str = "auto") -> list[str] | None:
    """argv to synthesize `text` into an audio file (AIFF on macOS, WAV elsewhere), or None if unavailable."""
    eng = engine if engine != "auto" else {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(system, "")
    if eng == "macos":
        return ["say", "-o", out_path, text]
    if eng == "windows":
        script = ("Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SetOutputToWaveFile({_ps_quote(out_path)}); $s.Speak({_ps_quote(text)}); $s.Dispose()")
        return ["powershell", "-NoProfile", "-Command", script]
    if eng == "linux":
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        return [exe, "-w", out_path, text] if exe else None
    return None


def to_voice_ogg(text: str, out_ogg: str, system: str | None = None, engine: str = "auto",
                 max_chars: int = 600, run=subprocess.run) -> bool:
    """Synthesize speech to an OGG/Opus file Telegram can play. Needs ffmpeg and an OS voice; returns False if either
    is missing (the caller then just sends text)."""
    import os
    import tempfile

    if not shutil.which("ffmpeg"):
        return False
    system = system or platform.system()
    spoken = clean_for_speech(text, max_chars)
    if not spoken:
        return False
    ext = ".aiff" if system == "Darwin" else ".wav"
    raw = tempfile.NamedTemporaryFile(suffix=ext, delete=False).name
    try:
        cmd = build_tts_file_command(spoken, raw, system, engine)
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

    @property
    def enabled(self) -> bool:
        return bool(self._v().get("speak")) and self._v().get("engine", "auto") != "off"

    def speak(self, text: str) -> None:
        if not self.enabled:
            return
        spoken = clean_for_speech(text, int(self._v().get("max_chars", 600)))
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
            cmd = build_command(text, self._system, self._v().get("engine", "auto"))
            if cmd is None:
                log.warning("no text-to-speech voice available on %s (try espeak-ng on Linux)", self._system)
                continue
            try:
                self._run(cmd, timeout=120, capture_output=True)
            except Exception as e:  # missing binary, timeout
                log.warning("speech failed: %s", e)

    def say_blocking(self, text: str) -> None:
        """Speak now and wait for it to finish — used by the voice loop so Tony doesn't talk over its own mic.
        Ignores the speak toggle (voice mode always speaks)."""
        spoken = clean_for_speech(text, int(self._v().get("max_chars", 600)))
        if not spoken:
            return
        cmd = build_command(spoken, self._system, self._v().get("engine", "auto"))
        if cmd is None:
            return
        try:
            self._run(cmd, timeout=120, capture_output=True)
        except Exception as e:
            log.warning("speech failed: %s", e)

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
