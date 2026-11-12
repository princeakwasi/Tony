"""The offline model works on this laptop: one that fits in memory is used, Ollama is started if it isn't running,
a too-slow model gives way to a smaller one, and the message says plainly what's wrong."""
import pytest

from jarvis.llm import client as C

GB = 2**30
MODELS = [{"name": "qwen2.5:14b-instruct", "size": int(9.0 * GB)}, {"name": "qwen2.5:7b-instruct", "size": int(4.7 * GB)},
          {"name": "qwen2.5:3b-instruct", "size": int(1.9 * GB)}, {"name": "nomic-embed-text:latest", "size": int(0.3 * GB)},
          {"name": "qwen2.5vl:3b", "size": int(3.2 * GB)}]


def test_too_big_for_12gb_uses_the_biggest_that_fits():
    use, why = C.choose_local("qwen2.5:14b-instruct", MODELS, 12 * GB)
    assert use == "qwen2.5:7b-instruct" and "too big for this computer's 12 GB memory" in why
    assert C.choose_local("qwen2.5:14b-instruct", MODELS, 32 * GB) == ("qwen2.5:14b-instruct", "")
    assert C.choose_local("qwen2.5vl:3b", MODELS, 12 * GB)[0] == "qwen2.5vl:3b"          # vision stays vision


def test_nothing_smaller_installed_says_so():
    use, why = C.choose_local("qwen2.5:14b-instruct", MODELS[:1], 12 * GB)
    assert use == "qwen2.5:14b-instruct" and "nothing smaller is installed" in why


def test_next_smaller_after_a_timeout():
    assert C.smaller_local("qwen2.5:7b-instruct", MODELS) == "qwen2.5:3b-instruct"
    assert C.smaller_local("qwen2.5:3b-instruct", MODELS) is None


class Boom(Exception):
    pass


class APIConnectionError(Exception):
    pass


class APITimeoutError(Exception):
    pass


def fake_client(outcomes):
    c = C.LLMClient("ollama", "http://localhost:11434/v1", "qwen2.5:14b-instruct", None)
    calls = []

    class Comp:
        def create(self, **kw):
            calls.append(kw["model"])
            o = outcomes.pop(0)
            if isinstance(o, Exception):
                raise o
            msg = type("M", (), {"content": o, "tool_calls": []})()
            return type("R", (), {"choices": [type("Ch", (), {"message": msg})()]})()
    c._client = type("O", (), {"chat": type("Chat", (), {"completions": Comp()})()})()
    return c, calls


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    C.OLLAMA_RESOLVED.clear()
    C._STARTED.clear()
    yield
    C.OLLAMA_RESOLVED.clear()


def test_first_use_switches_to_one_that_fits(monkeypatch):
    monkeypatch.setattr(C, "ollama_models", lambda base: MODELS)
    monkeypatch.setattr(C, "ram_bytes", lambda: 12 * GB)
    c, calls = fake_client(["hi"])
    assert c.chat([{"role": "user", "content": "hi"}]).content == "hi" and calls == ["qwen2.5:7b-instruct"]


def test_ollama_not_running_is_started(monkeypatch):
    models = {"list": []}
    monkeypatch.setattr(C, "ollama_models", lambda base: models["list"])
    monkeypatch.setattr(C, "ram_bytes", lambda: 32 * GB)

    def start(base):
        models["list"] = MODELS
        return True
    monkeypatch.setattr(C, "start_ollama", start)
    c, calls = fake_client([APIConnectionError("Connection error."), "hello"])
    assert c.chat([{"role": "user", "content": "hi"}]).content == "hello"
    assert calls == ["qwen2.5:14b-instruct", "qwen2.5:14b-instruct"]


def test_too_slow_gives_way_to_a_smaller_model(monkeypatch):
    monkeypatch.setattr(C, "ollama_models", lambda base: MODELS)
    monkeypatch.setattr(C, "ram_bytes", lambda: 32 * GB)            # "fits", but this CPU is still too slow
    c, calls = fake_client([APITimeoutError("Request timed out."), "ok"])
    assert c.chat([{"role": "user", "content": "hi"}]).content == "ok"
    assert calls == ["qwen2.5:14b-instruct", "qwen2.5:7b-instruct"] and C.OLLAMA_RESOLVED["qwen2.5:14b-instruct"] == "qwen2.5:7b-instruct"


def test_start_ollama_only_once_and_not_without_it(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(C.os, "name", "posix")
    assert C.start_ollama("http://localhost:11434/v1") is False
    assert C.start_ollama("http://localhost:11434/v1") is False      # not retried every message


def test_plain_words_when_the_local_model_fails():
    from conftest import ScriptedLLM
    from jarvis.llm.router import Router

    r = Router({"chat": [ScriptedLLM([APITimeoutError("Request timed out.")], label="ollama/qwen2.5:14b-instruct")]})
    r.sleep = lambda s: None
    try:
        r.chat("chat", [{"role": "user", "content": "x"}])
    except Exception as e:
        msg = getattr(e, "friendly", "")
    assert "too slow on this computer" in msg and "jarvis local-model qwen2.5:7b-instruct" in msg


def test_background_chores_dont_spend_groq_first():
    import yaml
    from pathlib import Path
    cfg = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
    first = cfg["roles"]["utility"][0]
    assert first["provider"] == "gemini" and "lite" in first["model"]
