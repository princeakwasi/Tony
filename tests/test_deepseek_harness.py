"""Two things taken from DeepSeek's agent harness: long tool results kept whole (read on with read_more), and
DeepSeek's own models as an optional paid backup."""
import json
import os

import pytest
import yaml

from conftest import ScriptedLLM, call
from jarvis import config as jconfig
from jarvis import spill
from jarvis.agent import Agent
from jarvis.llm.client import LLMClient
from jarvis.llm.router import Router, build_router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import Skill, SkillError
from jarvis.skills.read_more import ReadMore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


REAL_FOLDER = spill.folder


@pytest.fixture(autouse=True)
def _spill_here(tmp_path, monkeypatch):
    monkeypatch.setattr(spill, "folder", lambda: tmp_path / "spill")


def long_text(n=30000):
    return "".join(f"line {i:05d} " for i in range(n // 11 + 1))[:n]


# ---- the store ----

def test_short_text_is_left_alone(tmp_path):
    assert spill.clip("hello", 100) == "hello"
    assert not (tmp_path / "spill").exists()


def test_long_text_shows_the_start_and_keeps_the_whole():
    text = long_text()
    out = spill.clip(text, 7000)
    assert out.startswith(text[:6000]) and len(out) < 7500
    ref = spill.NOTE.search(out).group(1)
    assert spill.load(ref) == text
    assert f'start={len(text[:7000])}' in out and "find=" in out


def test_reading_on_walks_to_the_end():
    text = long_text(20000)
    ref = spill.NOTE.search(spill.clip(text, 7000)).group(1)
    got, start = "", 7000
    while True:
        part = spill.read(ref, start=start)
        body = part.split("\n", 1)[1].rsplit("\n[", 1)[0]
        got += body
        if "[that's the end]" in part:
            break
        start = int(part.rsplit("start=", 1)[1].rstrip(")]"))
    assert text[:7000] + got == text


def test_find_shows_where_a_word_is():
    text = long_text(15000) + " the PRICE is 42 cedis " + long_text(15000)
    ref = spill.NOTE.search(spill.clip(text, 7000)).group(1)
    out = spill.read(ref, find="price is")
    assert "1 time(s)" in out and "PRICE is 42 cedis" in out and "[at 15005]" in out
    assert "isn't anywhere" in spill.read(ref, find="banana")


def test_command_output_keeps_its_end_too():
    text = long_text() + "\nTraceback: ValueError at the very end"
    out = spill.clip(text, 7500, tail=1500)
    assert out.endswith("ValueError at the very end") and spill.NOTE.search(out)


def test_only_real_references_are_read(tmp_path):
    (tmp_path / "secret.txt").write_text("key")
    for bad in ("../secret", "r1234567", "rZZZZZZZZ", "/etc/passwd", ""):
        assert spill.load(bad) is None
    with pytest.raises(LookupError, match="no kept text"):
        spill.read("r00000000")


def test_old_files_are_tidied_away(tmp_path):
    refs = [spill.keep(f"text {i}") for i in range(spill.KEEP_FILES + 5)]
    assert len(list((tmp_path / "spill").glob("r*.txt"))) == spill.KEEP_FILES
    assert spill.load(refs[-1]) == f"text {spill.KEEP_FILES + 4}"


def test_falls_back_to_a_plain_cut_when_it_cant_keep(monkeypatch):
    monkeypatch.setattr(spill, "keep", lambda text: None)
    out = spill.clip(long_text(), 7000)
    assert out.endswith("[truncated, 30000 chars total]") and "read_more" not in out


def test_read_more_tool():
    ref = spill.keep(long_text())
    tool = ReadMore(SkillContext())
    assert tool.run(ref=ref, start=6000).startswith(f"[{ref}: characters 6000-12000 of 30000]")
    with pytest.raises(SkillError):
        tool.run(ref="r00000000")


# ---- the tools that read long things ----

def test_read_file_keeps_a_long_file(tmp_path):
    from jarvis.skills.files import ReadFile
    f = tmp_path / "book.txt"
    f.write_text(long_text(50000))
    out = ReadFile(SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)]}})).run(path=str(f))
    ref = spill.NOTE.search(out).group(1)
    assert len(out) < 7500 and spill.load(ref) == f.read_text()


def test_read_file_still_cant_open_the_kept_texts(tmp_path, monkeypatch):
    from jarvis.skills.files import ReadFile
    monkeypatch.setattr(spill, "folder", lambda: tmp_path / ".jarvis" / "spill")
    ref = spill.keep("kept")
    sk = ReadFile(SkillContext(config={"files": {"allowed_dirs": [str(tmp_path)],
                                                 "blocked_dirs": [str(tmp_path / ".jarvis")]}}))
    with pytest.raises(SkillError, match="(?i)personal|blocked|private|not allowed|off-limits"):
        sk.run(path=str(tmp_path / ".jarvis" / "spill" / f"{ref}.txt"))


def test_kept_texts_live_in_the_private_data_folder():
    from jarvis.skills.files import DEFAULT_BLOCKED_DIRS
    assert "~/.jarvis" in DEFAULT_BLOCKED_DIRS               # the file tools never open it
    assert str(REAL_FOLDER()).startswith(os.path.expanduser("~/.jarvis"))


def test_fetch_page_keeps_a_long_page(monkeypatch):
    from jarvis.skills import web

    class R:
        status_code = 200
        url = "https://example.org/a"
        text = "<html><body><p>" + long_text(40000) + "</p></body></html>"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(web.httpx, "get", lambda *a, **k: R())
    page = web.FetchPage(SkillContext())
    out = page.run(url="https://example.org/a")
    assert spill.NOTE.search(out) and out.startswith("line 00000")
    assert len(out.split("\n... [cut")[0]) == 6000          # the default amount, as before
    big = page.run(url="https://example.org/a", max_chars=20000)
    assert len(big.split("\n... [cut")[0]) == spill.SHOW     # never more than the loop can show


# ---- the agent loop ----

class LongOutput(Skill):
    name = "run_report"
    description = "Run the long report."

    def run(self) -> str:
        return long_text(40000) + "\nTOTAL: 1234 items"


def make_agent(memory, embedder, llm, **kw):
    ctx = SkillContext(memory=memory)
    reg = SkillRegistry([LongOutput(ctx), ReadMore(ctx)], embedder)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 10)]})
    agent = Agent(router, reg, memory, lambda d: True, top_k_skills=20, **kw)
    return agent


def test_a_long_tool_result_can_be_read_on(memory, embedder):
    llm = ScriptedLLM([call("run_report"), None, "Done: 1234 items."])

    def next_reply(messages, **k):
        tool = [m for m in messages if m["role"] == "tool"][-1]["content"]
        ref = spill.NOTE.search(tool).group(1)
        return call("read_more", json.dumps({"ref": ref, "start": 6000}), id="c2")

    real = llm.chat

    def chat(messages, tools=None, **k):
        if llm.replies and llm.replies[0] is None:
            llm.replies[0] = next_reply(messages)
        return real(messages, tools=tools, **k)

    llm.chat = chat
    agent = make_agent(memory, embedder, llm)
    try:
        assert agent.run("run the long report") == "Done: 1234 items."
        first = [m for m in llm.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert len(first) < 8000 and first.endswith("TOTAL: 1234 items")       # the start, and the end
        assert "read_more" in {t["function"]["name"] for t in llm.calls[1]["tools"]}
        more = [m for m in llm.calls[2]["messages"] if m["role"] == "tool"][1]["content"]
        assert "characters 6000-12000 of" in more
    finally:
        agent.wait_background(5)


# ---- DeepSeek ----

def cfg():
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_deepseek_is_an_optional_paid_backup():
    c = cfg()
    assert c["providers"]["deepseek"] == {"base_url": "https://api.deepseek.com", "api_key_env": "DEEPSEEK_API_KEY"}
    chat = [(r["provider"], r["model"]) for r in c["roles"]["chat"]]
    assert chat.index(("deepseek", "deepseek-flash")) == chat.index(("groq", "openai/gpt-oss-20b")) + 1   # free first
    assert ("deepseek", "deepseek-v4-pro") in [(r["provider"], r["model"]) for r in c["roles"]["reasoning"]]
    every = [r for chain in c["roles"].values() for r in chain if r["provider"] == "deepseek"]
    assert every and all(r["params"]["thinking"] == {"type": "disabled"} for r in every)
    assert c["limits"]["deepseek"]["rpm"] > 0


def test_deepseek_is_skipped_without_a_key_and_used_with_one(monkeypatch):
    c = cfg()
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    labels = [b.label for b in build_router(c).chains["chat"]]
    assert not any(lab.startswith("deepseek/") for lab in labels)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-" + "a" * 32)
    chain = build_router(c).chains["chat"]
    ds = [b for b in chain if b.label == "deepseek/deepseek-flash"]
    assert ds and ds[0].params == {"thinking": {"type": "disabled"}}
    assert ds[0].base_url.startswith("https://api.deepseek.com")


def test_thinking_off_is_sent_with_each_request(monkeypatch):
    sent = {}
    client = LLMClient("deepseek", "https://api.deepseek.com", "deepseek-flash", "sk-x",
                       params={"thinking": {"type": "disabled"}})

    class Msg:
        content, tool_calls = "hi", []

    class Resp:
        choices = [type("C", (), {"message": Msg()})()]

    monkeypatch.setattr(client._client.chat.completions, "create", lambda **kw: sent.update(kw) or Resp())
    assert client.chat([{"role": "user", "content": "hi"}]).content == "hi"
    assert sent["extra_body"] == {"thinking": {"type": "disabled"}}


def test_a_pasted_deepseek_key_is_recognised():
    key = "sk-0123456789abcdef0123456789abcdef"
    assert jconfig.guess_key_name(key) == "DEEPSEEK_API_KEY"
    assert jconfig.guess_key_name("sk-or-v1-" + "a" * 40) == "OPENROUTER_API_KEY"
    assert jconfig.find_secret(f"here is my deepseek key {key} thanks") == ("DEEPSEEK_API_KEY", key)
    assert jconfig.find_secret("sk-" + "a" * 48) is None                      # not every sk- key is DeepSeek's
    assert jconfig.not_a_key("DEEPSEEK_API_KEY") == "that's the name of the setting, not the key"


def test_doctor_and_safety_check_know_the_key():
    from jarvis import diagnostics, safety_audit
    assert "DEEPSEEK_API_KEY" in safety_audit.SECRET_NAMES
    assert "DEEPSEEK_API_KEY" in diagnostics._keys()


def test_a_long_video_transcript_is_kept(monkeypatch):
    from types import SimpleNamespace

    import youtube_transcript_api

    from jarvis.skills.youtube import YouTubeTranscript
    snips = [SimpleNamespace(text=f"sentence number {i} of the talk.", start=i * 3.0) for i in range(2000)]
    monkeypatch.setattr(youtube_transcript_api.YouTubeTranscriptApi, "fetch", lambda self, vid, languages: snips)
    out = YouTubeTranscript(SkillContext()).run(url="https://youtu.be/dQw4w9WgXcQ")
    assert out.startswith("[video dQw4w9WgXcQ") and len(out) < 7500
    ref = spill.NOTE.search(out).group(1)
    assert "sentence number 1999 of the talk." in spill.load(ref)
