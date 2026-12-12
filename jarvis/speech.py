"""Speech-to-text for voice notes. Uses an OpenAI-compatible transcription endpoint (Groq's free Whisper by default),
falling back to local faster-whisper when installed (`pip install faster-whisper`, works offline on CPU)."""
from __future__ import annotations

import io
import logging
import os
import re
from typing import Any

log = logging.getLogger(__name__)


# Words Whisper should spell right, beyond the config's list: your contacts' names and the phrases you taught Tony.
# (Whisper, like most speech recognition, is trained mostly on American/British English; naming the words it is
# likely to hear is the documented way to help it with other accents.) Set by build_app; none in tests.
_HINTS = None
HINT_CHARS = 600            # Whisper reads only the last ~224 tokens of its prompt


def set_hints(fn) -> None:
    global _HINTS
    _HINTS = fn


def memory_hints(memory) -> list[str]:
    words: list[str] = []
    try:
        from jarvis.memory.personal import personal
        words += [str(c.get("name") or "").strip() for c in personal(memory).all_contacts()]
    except Exception:
        log.debug("speech hints: no contacts", exc_info=True)
    try:
        from jarvis import dictionary
        words += [k for k in dictionary.load(memory) if len(k.split()) <= 4]
    except Exception:
        log.debug("speech hints: no dictionary", exc_info=True)
    return [w for w in words if w]


def hint_prompt(base: str) -> str:
    """The config's word list plus the user's own names and phrases, without repeats, kept within Whisper's limit."""
    words = [w.strip() for w in (base or "").split(",") if w.strip()]
    try:
        words += list(_HINTS() if _HINTS else [])
    except Exception:
        log.debug("speech hints failed", exc_info=True)
    seen, out = set(), []
    for w in words:
        if w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    text = ", ".join(out)
    return text if len(text) <= HINT_CHARS else text[:HINT_CHARS].rsplit(",", 1)[0]


class TranscriptionError(RuntimeError):
    pass


def transcribe(audio: bytes, filename: str, cfg: dict[str, Any], timeout: float = 60, allow_local: bool = True) -> str:
    """`timeout`/`allow_local=False` are for live talking (the dashboard): answer fast or fail fast, never sit for
    minutes loading a local model on the CPU."""
    sp = {"provider": "groq", "model": "whisper-large-v3", "local_model": "base", "language": None, "prompt": "", **cfg.get("speech", {})}
    errors = []
    prov = cfg.get("providers", {}).get(sp["provider"])
    if prov:
        env = prov.get("api_key_env")
        key = os.environ.get(env) if env else "not-needed"
        if key:
            try:
                from openai import OpenAI

                client = OpenAI(base_url=prov["base_url"], api_key=key, timeout=timeout, max_retries=0 if timeout < 60 else 1)
                kw = {"language": sp["language"]} if sp["language"] else {}
                prompt = hint_prompt(sp["prompt"])
                if prompt:
                    kw["prompt"] = prompt         # spelling hints for names Whisper tends to get wrong
                # the full model first: the faster "turbo" one is less accurate on accents (as Jarvis does)
                models = [sp["model"]] + [m for m in sp.get("backup_models", ["whisper-large-v3", "whisper-large-v3-turbo"]) if m != sp["model"]]
                for model in models:   # a busy/limited model: the other one has its own allowance
                    try:
                        r = client.audio.transcriptions.create(model=model, file=(filename, audio), **kw)
                    except Exception as e:
                        errors.append(f"{sp['provider']}/{model}: {e}")
                        if not re.search(r"429|rate|limit|503|overloaded|timed? ?out", str(e), re.I):
                            break   # a bad key or bad audio won't get better with another model
                        continue
                    text = (getattr(r, "text", "") or "").strip()
                    if text:
                        return text
                    errors.append(f"{sp['provider']}/{model}: empty transcript")
                    break
            except Exception as e:
                errors.append(f"{sp['provider']}: {e}")
        else:
            errors.append(f"{sp['provider']}: {env} not set")
    if not allow_local:
        raise TranscriptionError("couldn't transcribe (" + "; ".join(errors)[:300] + ")")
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
