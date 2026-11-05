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

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
