import wave
import io

import pytest

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.agent import Agent
from jarvis.app import App
from jarvis.approval import ApprovalPolicy
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.voice import VoiceChannel, VoiceLoop, pcm_to_wav


class FakeEngine:
    """Signals `wakes` wake events; record_command returns dummy audio. What is 'heard' comes from the transcriber."""
    def __init__(self, wakes=1):
        self.wakes = wakes
        self.recordings = 0
        self.closed = False

    def wait_for_wake(self):
        if self.wakes <= 0:
            return False
        self.wakes -= 1
        return True

    def record_command(self):
        self.recordings += 1
        return pcm_to_wav(b"\x00\x00" * 10)

    def close(self):
        self.closed = True


class FakeSpeaker:
    def __init__(self):
        self.spoken = []

    def say_blocking(self, t):
        self.spoken.append(t)


def make_app(memory, embedder, replies, approval="actions"):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
    cfg = {"approval": {"mode": approval}, "assistant": {"name": "Tony"}}
    ctx = SkillContext(config=cfg, memory=memory, router=router)
    reg = SkillRegistry.discover(ctx, embedder)
    ctx.registry = reg
    agent = Agent(router, reg, memory, confirm=channels.confirm, top_k_skills=40, learn=False)
    agent.approval = ApprovalPolicy(approval)
    return App(cfg, router, embedder, memory, reg, agent), llm


def build(memory, embedder, wakes, replies, transcripts):
    app, llm = make_app(memory, embedder, replies)
    engine = FakeEngine(wakes)
    speaker = FakeSpeaker()
    heard = list(transcripts)
    loop = VoiceLoop(app, engine, lambda wav, name: heard.pop(0) if heard else "", speaker,
                     wake_word="Tony", on_status=lambda s: None)
    return loop, engine, speaker, llm


def test_pcm_to_wav_is_valid():
    with wave.open(io.BytesIO(pcm_to_wav(b"\x01\x02" * 100, 16000))) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1


def test_wake_command_answer_cycle(memory, embedder):
    loop, engine, speaker, _ = build(memory, embedder, 1, [call("calculator", '{"expression":"2+2"}'), "It's 4."],
                                     ["what's 2 plus 2"])
    assert loop.handle_once() is True
    assert speaker.spoken[-1] == "It's 4." and engine.recordings == 1
    assert loop.handle_once() is False   # no more wakes -> loop ends


def test_empty_transcription_prompts_again(memory, embedder):
    loop, _, speaker, llm = build(memory, embedder, 1, ["unused"], [""])
    assert loop.handle_once() is True
    assert "didn't catch that" in speaker.spoken[-1] and llm.calls == []


def test_stop_phrase_acknowledged_without_running(memory, embedder):
    loop, _, speaker, llm = build(memory, embedder, 1, ["should not run"], ["go to sleep"])
    loop.handle_once()
    assert "going quiet" in speaker.spoken[-1].lower() and llm.calls == []


def test_run_greets_and_closes(memory, embedder):
    loop, engine, speaker, _ = build(memory, embedder, 1, ["Hi there."], ["hello"])
    loop.run()
    assert speaker.spoken[0] == "Tony online." and engine.closed


def test_voice_channel_confirm_yes(memory, embedder):
    loop, _, speaker, _ = build(memory, embedder, 0, [], [])
    loop.listen_phrase = lambda: "yes please"
    assert VoiceChannel(loop).confirm("run: ls") is True
    assert "wants to run: ls" in speaker.spoken[-1]


def test_voice_channel_confirm_unclear_then_no(memory, embedder):
    loop, _, speaker, _ = build(memory, embedder, 0, [], [])
    answers = iter(["hmm", "no"])
    loop.listen_phrase = lambda: next(answers)
    assert VoiceChannel(loop).confirm("delete it") is False
    assert "clear yes or no" in speaker.spoken[-1].lower()


def test_spoken_approval_gates_a_risky_action(memory, embedder, tmp_path):
    loop, _, speaker, llm = build(memory, embedder, 1, [call("run_shell", '{"command":"rm -rf /tmp/old-stuff"}'), "I won't."],
                                  ["delete my old stuff", "no"])   # command, then the spoken 'no' to the confirm
    loop.app.cfg["files"] = {"allowed_dirs": [str(tmp_path)]}
    loop.handle_once()
    tool_msg = [m for m in llm.calls[-1]["messages"] if m["role"] == "tool"][0]["content"]
    assert "declined" in tool_msg and speaker.spoken[-1] == "I won't."
