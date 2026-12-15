"""Kokoro: a natural neural voice that runs on this computer (kokoro-onnx, about 120 MB, downloaded once).

Piper starts a new program for every sentence and loads its voice each time (2-4 seconds before anything is said).
Kokoro is loaded once into Tony's own process and stays there, so the first words come out in well under a second, and
speech.py can start playing the first sentence while the next is still being made.

Never raises: if it can't be set up (no internet, the part won't install) it says so in the log and returns None, and
the caller falls back to Piper, then the computer's own voice, so Tony is never silent. A failed set-up isn't retried
for half an hour.
"""
from __future__ import annotations

import io
import logging
import threading
import time
import urllib.request
import wave
from pathlib import Path

log = logging.getLogger(__name__)

BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODEL, VOICES = "kokoro-v1.0.int8.onnx", "voices-v1.0.bin"
DEFAULT_VOICE = "bm_george"                 # British male; bm_lewis / am_michael / am_adam are other deep ones
RETRY_AFTER = 30 * 60

_lock = threading.Lock()
_engine = None
_failed_at = 0.0


def cache_dir(path: Path | str | None = None) -> Path:
    return Path(path or "~/.jarvis/models/kokoro").expanduser()


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    if tmp.stat().st_size < 1_000_000:
        tmp.unlink(missing_ok=True)
        raise OSError(f"{dest.name} came down too small")
    tmp.replace(dest)


def _load(cache: Path | str | None = None, download=None, ensure_part=None):
    """The loaded model, or None (and why in the log)."""
    global _engine, _failed_at
    with _lock:
        if _engine is not None:
            return _engine
        if time.time() - _failed_at < RETRY_AFTER:
            return None
        try:
            if ensure_part is None:
                from jarvis import parts
                ok, why = parts.ensure_module("kokoro_onnx")
                if not ok:
                    raise RuntimeError(why)
            d = cache_dir(cache)
            for name in (MODEL, VOICES):
                if not (d / name).exists():
                    (download or _download)(BASE + name, d / name)
            from kokoro_onnx import Kokoro
            _engine = Kokoro(str(d / MODEL), str(d / VOICES))
            return _engine
        except Exception as e:
            _failed_at = time.time()
            log.warning("kokoro: not available (%s)", e)
            return None


def ready_fast(cache: Path | str | None = None) -> bool:
    """True if it can be used right now without a download or an install (loaded, or only needs loading: about a second)."""
    if _engine is not None:
        return True
    import importlib.util
    d = cache_dir(cache)
    return (time.time() - _failed_at >= RETRY_AFTER and importlib.util.find_spec("kokoro_onnx") is not None
            and (d / MODEL).exists() and (d / VOICES).exists())


def warm(cache: Path | str | None = None) -> None:
    """Load it in the background so the first reply isn't the one that waits."""
    threading.Thread(target=_load, args=(cache,), daemon=True, name="kokoro-warm").start()


def lang_for(voice: str) -> str:
    return "en-gb" if (voice or DEFAULT_VOICE)[:1] == "b" else "en-us"


def synthesize(text: str, voice: str | None = None, speed: float = 1.0, cache: Path | str | None = None) -> bytes | None:
    """`text` as WAV bytes (16-bit mono), or None if Kokoro can't be used right now."""
    k = _load(cache)
    if k is None:
        return None
    v = voice or DEFAULT_VOICE
    try:
        audio, rate = k.create(text, voice=v, speed=float(speed or 1.0), lang=lang_for(v))
        import numpy as np
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(rate))
            w.writeframes(pcm)
        return buf.getvalue()
    except Exception as e:
        log.warning("kokoro: couldn't say %r (%s)", text[:40], e)
        return None
