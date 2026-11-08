"""Speech-to-text for voice notes. Uses an OpenAI-compatible transcription endpoint (Groq's free Whisper by default),
falling back to local faster-whisper when installed (`pip install faster-whisper`, works offline on CPU)."""
from __future__ import annotations

import io
import logging
import os
from typing import Any

log = logging.getLogger(__name__)


class TranscriptionError(RuntimeError):
    pass


def transcribe(audio: bytes, filename: str, cfg: dict[str, Any]) -> str:
    sp = {"provider": "groq", "model": "whisper-large-v3-turbo", "local_model": "base", "language": None, "prompt": "", **cfg.get("speech", {})}
    errors = []
    prov = cfg.get("providers", {}).get(sp["provider"])
    if prov:
        env = prov.get("api_key_env")
        key = os.environ.get(env) if env else "not-needed"
        if key:
            try:
                from openai import OpenAI

                client = OpenAI(base_url=prov["base_url"], api_key=key, timeout=60, max_retries=1)
                kw = {"language": sp["language"]} if sp["language"] else {}
                if sp["prompt"]:
                    kw["prompt"] = sp["prompt"]   # spelling hints for names Whisper tends to get wrong
                r = client.audio.transcriptions.create(model=sp["model"], file=(filename, audio), **kw)
                text = (getattr(r, "text", "") or "").strip()
                if text:
                    return text
                errors.append(f"{sp['provider']}: empty transcript")
            except Exception as e:
                errors.append(f"{sp['provider']}: {e}")
        else:
            errors.append(f"{sp['provider']}: {env} not set")
    try:
        from faster_whisper import WhisperModel  # optional dependency

        model = WhisperModel(sp["local_model"], device="cpu", compute_type="int8")
        segments, _ = model.transcribe(io.BytesIO(audio), language=sp["language"])
        text = " ".join(s.text.strip() for s in segments).strip()
        if text:
            return text
        errors.append("local whisper: empty transcript")
    except ImportError:
        errors.append("local whisper: faster-whisper not installed")
    except Exception as e:
        errors.append(f"local whisper: {e}")
    raise TranscriptionError("couldn't transcribe the voice note (" + "; ".join(errors) + ")")
