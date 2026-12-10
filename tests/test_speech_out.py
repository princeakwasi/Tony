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


def test_tts_file_command_per_os():
    from jarvis.speech_out import build_tts_file_command
    assert build_tts_file_command("hi", "/tmp/o.aiff", "Darwin")[:3] == ["say", "-o", "/tmp/o.aiff"]
    win = build_tts_file_command("hi", "C:\\o.wav", "Windows")
    assert win[0] == "powershell" and "SetOutputToWaveFile" in win[-1]


def test_to_voice_ogg_returns_false_without_ffmpeg(monkeypatch):
    from jarvis import speech_out
    monkeypatch.setattr(speech_out.shutil, "which", lambda n: None)   # no ffmpeg
    assert speech_out.to_voice_ogg("hello", "/tmp/out.ogg", system="Darwin") is False


def test_to_voice_ogg_runs_tts_then_ffmpeg(monkeypatch, tmp_path):
    from jarvis import speech_out
    monkeypatch.setattr(speech_out.shutil, "which", lambda n: "/usr/bin/" + n)
    calls = []
    out = str(tmp_path / "out.ogg")

    def fake_run(cmd, **k):
        calls.append(cmd[0])
        # first call = TTS to raw file; create it. second = ffmpeg -> create ogg
        if cmd[0] == "say":
            open(cmd[2], "wb").write(b"RAW")
        elif cmd[0] == "ffmpeg":
            open(cmd[cmd.index("-i") + 2] if False else out, "wb").write(b"OGG")

    monkeypatch.setattr(speech_out.subprocess, "run", fake_run)
    assert speech_out.to_voice_ogg("hello there", out, system="Darwin", engine="macos", run=fake_run) is True
    assert "say" in calls and "ffmpeg" in calls and (tmp_path / "out.ogg").read_bytes() == b"OGG"


DEEP = {"gender": "male", "pitch": 0.8, "rate": 0.95}


def test_windows_deep_male_voice():
    script = build_command("Tony & <co>", "Windows", "auto", DEEP)[-1]
    assert "SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Male)" in script
    assert "prosody pitch='low'" in script and "SecurityElement]::Escape" in script  # text is XML-escaped
    assert "catch { $s.Speak($t) }" in script  # plain speech if SSML isn't supported
    assert "$s.Rate=-1" in script


def test_windows_named_voice_and_normal_pitch():
    script = build_command("hi", "Windows", "auto", {"os_voice": "Microsoft David Desktop", "pitch": 1.0})[-1]
    assert "SelectVoice('Microsoft David Desktop')" in script and "prosody" not in script


def test_macos_and_linux_voice_options(monkeypatch):
    assert build_command("hi", "Darwin", "auto", {"os_voice": "Daniel", "rate": 0.9}) == ["say", "-v", "Daniel", "-r", "157", "hi"]
    monkeypatch.setattr("jarvis.speech_out.shutil.which", lambda n: "/usr/bin/espeak-ng" if "espeak-ng" in n else None)
    assert build_command("hi", "Linux", "auto", DEEP) == ["/usr/bin/espeak-ng", "-v", "en+m3", "-p", "40", "-s", "166", "hi"]


def test_voice_note_file_uses_the_same_voice():
    from jarvis.speech_out import build_tts_file_command
    script = build_tts_file_command("hi", r"C:\t\a.wav", "Windows", "auto", DEEP)[-1]
    assert "SetOutputToWaveFile" in script and "VoiceGender]::Male" in script and "pitch='low'" in script


def test_voice_says_the_assistants_name_not_jarvis():
    from jarvis.speech_out import spoken_name
    t = "Run `jarvis doctor`, then JARVIS will check. Jarvis-like names stay readable."
    out = clean_for_speech(t, name="Tony")
    assert "jarvis" not in out.lower() and out.startswith("Run Tony doctor, then Tony will check.")
    assert spoken_name("hi jarvis", None) == "hi jarvis" and spoken_name("hi jarvis", "Jarvis") == "hi jarvis"
    assert spoken_name("ajarvisx", "Tony") == "ajarvisx"  # whole words only


def test_speaker_uses_configured_name():
    ran = []
    s = Speaker({"assistant": {"name": "Tony"}, "voice": {"speak": True}}, run=lambda cmd, **kw: ran.append(cmd), system="Darwin")
    s.say_blocking("Try jarvis set voice.pitch 0.7")
    assert "Tony" in ran[0][-1] and "jarvis" not in ran[0][-1].lower()


# ---- the Piper (natural / 'Jarvis') voice, with fallback to the OS voice ----------------------------------------

def test_prefer_piper_only_for_explicit_piper():
    from jarvis import speech_out as so
    assert so._prefer_piper({"engine": "piper"}) is True
    assert so._prefer_piper({"engine": "auto"}) is False
    assert so._prefer_piper({}) is False
    assert so._os_engine("piper") == "auto" and so._os_engine("auto") == "auto"
    assert so._os_engine("windows") == "windows"


def test_wav_player_per_os(monkeypatch):
    from jarvis import speech_out as so
    assert so._wav_player("/t/a.wav", "Darwin") == ["afplay", "/t/a.wav"]
    win = so._wav_player("/t/a.wav", "Windows")
    assert win[0] == "powershell" and "SoundPlayer" in win[-1]
    monkeypatch.setattr(so.shutil, "which", lambda n: "/usr/bin/aplay" if n == "aplay" else None)
    assert so._wav_player("/t/a.wav", "Linux") == ["/usr/bin/aplay", "/t/a.wav"]
    monkeypatch.setattr(so.shutil, "which", lambda n: None)
    assert so._wav_player("/t/a.wav", "Linux") is None


def test_speaker_uses_piper_then_plays_the_wav(monkeypatch):
    from jarvis import piper_voice, speech_out as so
    monkeypatch.setattr(piper_voice, "synthesize_wav",
                        lambda text, out, voice=None, run=None, **k: (open(out, "wb").write(b"RIFF") or True))
    ran = []
    sp = so.Speaker({"voice": {"speak": True, "engine": "piper"}}, run=lambda cmd, **k: ran.append(cmd),
                    system="Darwin")
    sp.speak("Hello sir")
    for _ in range(100):
        if ran:
            break
        time.sleep(0.01)
    sp.stop()
    assert ran and ran[0][0] == "afplay"                 # played the Piper WAV, not `say`


def test_speaker_falls_back_to_os_voice_when_piper_fails(monkeypatch):
    from jarvis import piper_voice, speech_out as so
    monkeypatch.setattr(piper_voice, "synthesize_wav", lambda *a, **k: False)
    ran = []
    sp = so.Speaker({"voice": {"speak": True, "engine": "piper"}}, run=lambda cmd, **k: ran.append(cmd),
                    system="Darwin")
    sp.speak("Hello sir")
    for _ in range(100):
        if ran:
            break
        time.sleep(0.01)
    sp.stop()
    assert ran and ran[0][0] == "say"                    # fell back to the computer's own voice


def test_to_voice_ogg_uses_piper_when_selected(monkeypatch, tmp_path):
    from jarvis import piper_voice, speech_out as so
    monkeypatch.setattr(so.shutil, "which", lambda n: "/usr/bin/ffmpeg" if n == "ffmpeg" else None)
    used = {}

    def fake_synth(text, out, voice=None, run=None, **k):
        used["piper"] = True
        open(out, "wb").write(b"RIFFfake")
        return True

    monkeypatch.setattr(piper_voice, "synthesize_wav", fake_synth)

    def run(cmd, **k):
        if cmd and cmd[0] == "ffmpeg":
            open(cmd[-1], "wb").write(b"OggS")

    ok = so.to_voice_ogg("Hello sir", str(tmp_path / "v.ogg"), system="Linux", engine="piper", run=run)
    assert ok and used.get("piper")
