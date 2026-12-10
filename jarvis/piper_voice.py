"""The Piper voice — a natural, offline, neural text-to-speech voice (the one the Jarvis project uses by default:
`en_US-ryan-medium`, a deep male voice). `speech_out.py` uses this when `voice.engine` is `piper`, and falls back to
the computer's own built-in voice if Piper can't be set up here, so Tony never goes silent.

Setup is automatic and one-time, done the first time Tony speaks:
  1. find a Python that can run `piper-tts` (it needs onnxruntime, i.e. Python 3.10–3.13),
  2. `pip install --user piper-tts` into it if it isn't there already,
  3. download the ~60 MB voice model into ~/.cache/jarvis/piper.
The model is never committed to the repo; it lives in that cache. Nothing here imports `piper` in-process — it shells
out to the Python that has it — so importing this module is always cheap and safe, even where Piper isn't installed.
"""
from __future__ import annotations

import logging
import platform
import shutil
import ssl
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

try:
    import certifi
    _CAFILE = certifi.where()
except Exception:                                    # certifi should be present, but never fail to import over it
    _CAFILE = None

log = logging.getLogger(__name__)

DEFAULT_VOICE = "en_US-ryan-medium"
CACHE_DIR = Path.home() / ".cache" / "jarvis" / "piper"
HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
PYTHON_VERSIONS = ["3.11", "3.12", "3.13", "3.10"]

_python: list[str] | None = None                     # an argv prefix for a Python that can run piper-tts
_error: str | None = None                            # sticky: a broken setup isn't retried on every reply
_lock = threading.Lock()


def _reset() -> None:
    """Forget the cached interpreter / error (tests only)."""
    global _python, _error
    _python, _error = None, None


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ctx = ssl.create_default_context(cafile=_CAFILE) if _CAFILE else ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "Jarvis/1.0"})
    with urllib.request.urlopen(req, context=ctx, timeout=120) as resp:
        dest.write_bytes(resp.read())


def _python_has_piper(python_cmd: list[str]) -> bool:
    try:
        r = subprocess.run(python_cmd + ["-c", "import piper"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _candidate_pythons() -> list[list[str]]:
    """Pythons (argv prefixes) that might run piper-tts, best first. On Windows the `py` launcher (`py -3.11`) is
    what reliably finds a specific version, since stock Windows has no `python3.11`-style executable on PATH."""
    out: list[list[str]] = []
    for v in PYTHON_VERSIONS:
        p = shutil.which(f"python{v}")
        if p:
            out.append([p])
    if platform.system() == "Windows":
        launcher = shutil.which("py")
        if launcher:
            out += [[launcher, f"-{v}"] for v in PYTHON_VERSIONS]
    return out


def _find_python_with_piper() -> list[str] | None:
    for cand in [[sys.executable]] + _candidate_pythons():
        if _python_has_piper(cand):
            return cand
    return None


def _install_piper_into(python_cmd: list[str]) -> None:
    r = subprocess.run(python_cmd + ["-m", "pip", "install", "--user", "-q", "piper-tts"],
                       capture_output=True, text=True, timeout=300)
    if not _python_has_piper(python_cmd):            # pip can report a non-fatal error; trust the import, not the code
        raise RuntimeError(r.stderr.strip() or "pip install piper-tts failed")


def _model_base(voice: str) -> str:
    region, name, quality = voice.split("-", 2)      # en_US-ryan-medium -> en_US, ryan, medium
    lang = region.split("_")[0]                       # en
    return f"{HF_BASE}/{lang}/{region}/{name}/{quality}"


def model_path(voice: str | None = None, cache_dir: Path | str | None = None) -> Path:
    cache = Path(cache_dir) if cache_dir else CACHE_DIR
    return cache / f"{voice or DEFAULT_VOICE}.onnx"


def ensure_ready(voice: str | None = None, cache_dir: Path | str | None = None, download=None) -> list[str]:
    """Make Piper usable: find/install a capable Python and download the voice model. -> the Python argv prefix.
    Raises RuntimeError (sticky) if it can't be set up on this machine."""
    global _python, _error
    v = voice or DEFAULT_VOICE
    cache = Path(cache_dir) if cache_dir else CACHE_DIR
    fetch = download or _download
    with _lock:
        if _error:
            raise RuntimeError(_error)
        try:
            if _python is None:
                py = _find_python_with_piper()
                if not py:
                    cands = _candidate_pythons()
                    if not cands:
                        raise RuntimeError("no Python 3.10–3.13 found to run piper-tts; install one to use the "
                                           "Piper voice (Tony will use the computer's own voice meanwhile)")
                    py = cands[0]
                    log.info("piper: installing piper-tts into %s (one-time)", " ".join(py))
                    _install_piper_into(py)
                _python = py
            base = _model_base(v)
            mp, cp = cache / f"{v}.onnx", cache / f"{v}.onnx.json"
            if not mp.exists():
                log.info("piper: downloading voice %s (~60MB, one-time)", v)
                fetch(f"{base}/{v}.onnx", mp)
            if not cp.exists():
                fetch(f"{base}/{v}.onnx.json", cp)
            return _python
        except Exception as e:
            _error = f"couldn't set up the Piper voice — {e}"
            raise RuntimeError(_error) from e


def synthesize_wav(text: str, out_wav: str, voice: str | None = None, cache_dir: Path | str | None = None,
                   run=subprocess.run, download=None) -> bool:
    """Speak `text` into a WAV file with the Piper voice. -> True on success, False to let the caller fall back to
    the computer's own voice. Never raises."""
    v = voice or DEFAULT_VOICE
    try:
        python_cmd = ensure_ready(v, cache_dir, download=download)
    except Exception as e:
        log.info("piper: not available (%s)", e)
        return False
    try:
        run(python_cmd + ["-m", "piper", "-m", str(model_path(v, cache_dir)), "--output_file", str(out_wav)],
            input=text.encode("utf-8"), timeout=120, capture_output=True)
    except Exception as e:
        log.warning("piper: synthesis failed (%s)", e)
        return False
    try:
        p = Path(out_wav)
        return p.exists() and p.stat().st_size > 0
    except OSError:
        return False
