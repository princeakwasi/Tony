import time

import pytest

from jarvis.speech_out import Speaker, build_command, clean_for_speech


def test_clean_strips_code_links_markdown_and_caps():
    t = clean_for_speech("Here is **bold** and `x=1` and a block:\n```\ncode\n```\nsee https://example.com/x now")
    assert "**" not in t and "```" not in t and "https://" not in t
    assert "a link" in t and "bold" in t and "x=1" in t and "(code)" in t


def test_clean_truncates_at_sentence():
    long = "First sentence here. " + "word " * 300
    out = clean_for_speech(long, max_chars=60)
    assert out.endswith("…") and len(out) <= 64 and out.startswith("First sentence here.")


@pytest.mark.parametrize("system,engine,head", [
    ("Darwin", "auto", "say"), ("Windows", "auto", "powershell"), ("Darwin", "macos", "say"),
])
def test_build_command_per_os(system, engine, head):
    cmd = build_command("hello", system, engine)
    assert cmd and cmd[0] == head
    assert any("hello" in part for part in cmd)


def test_windows_escapes_quotes():
    cmd = build_command("it's me", "Windows", "auto")
    assert "''" in cmd[-1]  # single quote doubled for PowerShell


def test_linux_needs_espeak(monkeypatch):
    monkeypatch.setattr("jarvis.speech_out.shutil.which", lambda n: None)
    assert build_command("hi", "Linux", "auto") is None
    monkeypatch.setattr("jarvis.speech_out.shutil.which", lambda n: "/usr/bin/espeak-ng" if "espeak-ng" in n else None)
    assert build_command("hi", "Linux", "auto") == ["/usr/bin/espeak-ng", "hi"]


def test_unknown_os_returns_none():
    assert build_command("hi", "Plan9", "auto") is None


def test_speaker_runs_command_when_enabled():
    ran = []
    cfg = {"voice": {"speak": True, "engine": "macos"}}
    sp = Speaker(cfg, run=lambda cmd, **k: ran.append(cmd), system="Darwin")
    sp.speak("Hello there")
    for _ in range(100):
        if ran:
            break
        time.sleep(0.01)
    sp.stop()
    assert ran and ran[0][0] == "say" and "Hello there" in ran[0][1]


def test_speaker_silent_when_disabled_or_off():
    ran = []
    run = lambda cmd, **k: ran.append(cmd)
    Speaker({"voice": {"speak": False}}, run=run, system="Darwin").speak("x")
    Speaker({"voice": {"speak": True, "engine": "off"}}, run=run, system="Darwin").speak("x")
    time.sleep(0.05)
    assert ran == []


def test_speaker_reads_config_live():
    ran = []
    cfg = {"voice": {"speak": False, "engine": "macos"}}
    sp = Speaker(cfg, run=lambda cmd, **k: ran.append(cmd), system="Darwin")
    sp.speak("ignored"); time.sleep(0.03)
    assert ran == []
    cfg["voice"]["speak"] = True          # /speak toggle flips it live
    sp.speak("now spoken")
    for _ in range(100):
        if ran:
            break
        time.sleep(0.01)
    sp.stop()
    assert ran and "now spoken" in ran[0][1]
