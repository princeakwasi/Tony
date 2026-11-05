import sys

import pytest

from jarvis import speech

CFG = {"providers": {"groq": {"base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"}},
       "speech": {"provider": "groq", "model": "whisper-large-v3-turbo"}}


def test_transcribe_via_openai_compatible_api(monkeypatch):
    seen = {}

    class FakeClient:
        def __init__(self, base_url, api_key, **kw):
            seen.update(base_url=base_url, key=api_key)
            self.audio = self
            self.transcriptions = self

        def create(self, model, file, **kw):
            seen.update(model=model, name=file[0], size=len(file[1]))
            return type("R", (), {"text": " remind me to call Ama "})()

    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setattr("openai.OpenAI", FakeClient)
    assert speech.transcribe(b"abc", "voice.ogg", CFG) == "remind me to call Ama"
    assert seen == {"base_url": "https://api.groq.com/openai/v1", "key": "k", "model": "whisper-large-v3-turbo", "name": "voice.ogg", "size": 3}


def test_transcribe_reports_why_it_failed(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # simulate not installed
    with pytest.raises(speech.TranscriptionError, match="GROQ_API_KEY not set.*faster-whisper not installed"):
        speech.transcribe(b"abc", "voice.ogg", CFG)
