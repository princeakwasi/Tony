"""Gemini's thought signatures, the tool history fallback, and a local model that isn't installed."""
import pytest

from jarvis.llm import client as C
from jarvis.llm.client import AssistantMessage, LLMClient, ToolCall


def turn(sig=None):
    call = {"id": "c1", "type": "function", "function": {"name": "weather", "arguments": '{"city": "Accra"}'}}
    if sig:
        call["extra_content"] = {"google": {"thought_signature": sig}}
    return [{"role": "system", "content": "sys"}, {"role": "user", "content": "weather?"},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": "24C sunny"}]


def test_sdk_keeps_geminis_signature_and_we_send_it_back():
    from openai.types.chat import ChatCompletionMessageToolCall
    tc = ChatCompletionMessageToolCall.model_validate({
        "id": "c1", "type": "function", "function": {"name": "weather", "arguments": "{}"},
        "extra_content": {"google": {"thought_signature": "SIG123"}}})
    extra = C._extra(tc)
    assert extra == {"extra_content": {"google": {"thought_signature": "SIG123"}}}
    d = AssistantMessage(tool_calls=[ToolCall("c1", "weather", "{}", extra)]).to_dict()
    assert d["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "SIG123"


def test_gemini_gets_signatures_others_dont():
    g = C.for_provider("gemini", turn())
    assert g[2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == C.SKIP_SIGNATURE
    assert C.for_provider("gemini", turn("REAL"))[2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "REAL"
    groq = C.for_provider("groq", turn("REAL"))
    assert "extra_content" not in groq[2]["tool_calls"][0]
    assert "extra_content" in turn("REAL")[2]["tool_calls"][0]                # the original is never changed


def test_flatten_keeps_what_happened_as_text():
    flat = C.flatten_tools(turn("x"))
    assert all(m["role"] in ("system", "user", "assistant") and "tool_calls" not in m for m in flat)
    assert 'weather({"city": "Accra"})' in flat[2]["content"] and "24C sunny" in flat[3]["content"]
    assert flat[3]["content"].startswith("[Result of weather]")


class Boom(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status_code = status


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def create(self, **kw):
        self.calls.append(kw)
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        msg = type("M", (), {"content": o, "tool_calls": []})()
        return type("R", (), {"choices": [type("Ch", (), {"message": msg})()]})()


def client(provider, model, outcomes):
    c = LLMClient(provider, "http://localhost:11434/v1" if provider == "ollama" else "https://x/v1", model, "k")
    fake = FakeCompletions(outcomes)
    c._client = type("O", (), {"chat": type("Chat", (), {"completions": fake})()})()
    return c, fake


def test_gemini_signature_error_retries_as_plain_text():
    c, fake = client("gemini", "gemini-3.5-flash", [
        Boom("Error code: 400 - INVALID_ARGUMENT - Function call is missing a thought_signature in functionCall"), "It's 24C."])
    assert c.chat(turn()).content == "It's 24C."
    first, second = fake.calls
    assert first["messages"][2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == C.SKIP_SIGNATURE
    assert not any(m["role"] == "tool" or m.get("tool_calls") for m in second["messages"])


def test_other_errors_are_not_swallowed():
    c, _ = client("gemini", "gemini-3.5-flash", [Boom("Error code: 400 - something else")])
    with pytest.raises(Boom):
        c.chat(turn())


@pytest.mark.parametrize("wanted,installed,pick", [
    ("qwen2.5:3b-instruct", ["nomic-embed-text:latest", "qwen2.5:7b-instruct", "llama3.2:3b"], "qwen2.5:7b-instruct"),
    ("qwen2.5:3b-instruct", ["nomic-embed-text:latest", "qwen3:4b", "qwen2.5vl:3b"], "qwen3:4b"),
    ("qwen2.5:3b-instruct", ["llama3.2:3b", "nomic-embed-text"], "llama3.2:3b"),
    ("qwen2.5vl:3b", ["qwen3:4b", "llava:7b"], "llava:7b"),
    ("qwen2.5:3b-instruct", ["nomic-embed-text"], None)])
def test_pick_installed(wanted, installed, pick):
    assert C.pick_installed(wanted, installed) == pick


def test_missing_local_model_switches_to_an_installed_one(monkeypatch):
    C.OLLAMA_RESOLVED.clear()
    monkeypatch.setattr(C, "ollama_installed", lambda base: ["nomic-embed-text:latest", "qwen3:4b"])
    c, fake = client("ollama", "qwen2.5:3b-instruct", [Boom('model "qwen2.5:3b-instruct" not found', 404), "Hi"])
    assert c.chat([{"role": "user", "content": "hi"}]).content == "Hi"
    assert [k["model"] for k in fake.calls] == ["qwen2.5:3b-instruct", "qwen3:4b"] and c.model == "qwen3:4b"
    c2, _ = client("ollama", "qwen2.5:3b-instruct", ["x"])
    assert c2.model == "qwen3:4b"                      # remembered for the next client
    C.OLLAMA_RESOLVED.clear()


def test_default_wait_for_a_free_model_is_a_minute():
    from jarvis.llm.router import build_router
    r = build_router({"providers": {}, "roles": {}})
    assert r.max_wait == 60
