"""The Piper voice (the natural, offline 'Jarvis' voice): building the synth command, downloading the model on first
use, installing piper-tts when missing, and failing soft so Tony falls back to the computer's own voice."""
from pathlib import Path

import pytest

from jarvis import piper_voice


@pytest.fixture(autouse=True)
def _reset_piper():
    piper_voice._reset()
    yield
    piper_voice._reset()


def test_model_url_is_built_from_the_voice_name():
    assert piper_voice._model_base("en_US-ryan-medium") == (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium")


def test_synthesize_wav_builds_the_piper_command(monkeypatch, tmp_path):
    monkeypatch.setattr(piper_voice, "ensure_ready", lambda *a, **k: ["py", "-3.11"])
    seen = {}

    def run(cmd, input=None, **k):
        seen["cmd"], seen["input"] = cmd, input
        Path(cmd[cmd.index("--output_file") + 1]).write_bytes(b"RIFFfake")

    ok = piper_voice.synthesize_wav("hello sir", str(tmp_path / "o.wav"), voice="en_US-ryan-medium",
                                    cache_dir=tmp_path, run=run)
    assert ok is True
    assert seen["cmd"][:4] == ["py", "-3.11", "-m", "piper"] and "--output_file" in seen["cmd"]
    assert "en_US-ryan-medium.onnx" in " ".join(seen["cmd"]) and seen["input"] == b"hello sir"


def test_synthesize_returns_false_when_piper_unavailable(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("no piper here")
    monkeypatch.setattr(piper_voice, "ensure_ready", boom)
    assert piper_voice.synthesize_wav("hi", str(tmp_path / "o.wav"), cache_dir=tmp_path) is False


def test_synthesize_returns_false_when_no_audio_is_written(monkeypatch, tmp_path):
    monkeypatch.setattr(piper_voice, "ensure_ready", lambda *a, **k: ["python3"])
    assert piper_voice.synthesize_wav("hi", str(tmp_path / "o.wav"), cache_dir=tmp_path,
                                      run=lambda *a, **k: None) is False      # run wrote nothing


def test_ensure_ready_downloads_the_model(monkeypatch, tmp_path):
    monkeypatch.setattr(piper_voice, "_find_python_with_piper", lambda: ["python3"])
    got = []
    py = piper_voice.ensure_ready(voice="en_US-ryan-medium", cache_dir=tmp_path,
                                  download=lambda url, dest: got.append(url) or dest.write_bytes(b"m"))
    assert py == ["python3"]
    assert any(u.endswith("en_US-ryan-medium.onnx") for u in got)
    assert any(u.endswith("en_US-ryan-medium.onnx.json") for u in got)
    assert "/en/en_US/ryan/medium/" in got[0]


def test_ensure_ready_installs_piper_when_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(piper_voice, "_find_python_with_piper", lambda: None)
    monkeypatch.setattr(piper_voice, "_candidate_pythons", lambda: [["py", "-3.11"]])
    installed = []
    monkeypatch.setattr(piper_voice, "_install_piper_into", lambda cmd: installed.append(cmd))
    py = piper_voice.ensure_ready(cache_dir=tmp_path, download=lambda u, d: d.write_bytes(b"m"))
    assert py == ["py", "-3.11"] and installed == [["py", "-3.11"]]


def test_without_a_suitable_python_it_raises_and_is_sticky(monkeypatch, tmp_path):
    monkeypatch.setattr(piper_voice, "_find_python_with_piper", lambda: None)
    monkeypatch.setattr(piper_voice, "_candidate_pythons", lambda: [])
    with pytest.raises(RuntimeError) as e:
        piper_voice.ensure_ready(cache_dir=tmp_path)
    assert "Python" in str(e.value)
    monkeypatch.setattr(piper_voice, "_candidate_pythons", lambda: [["python3"]])   # now one appears...
    with pytest.raises(RuntimeError):                                               # ...but the error is sticky
        piper_voice.ensure_ready(cache_dir=tmp_path)
