"""Exercises the real OpenAI SDK path (incl. streamed tool-call deltas) against a local fake server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from jarvis.llm.client import LLMClient


def _chunk(delta, finish=None):
    return {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


STREAM = [
    _chunk({"role": "assistant", "content": None, "tool_calls": [
        {"index": 0, "id": "call_1", "type": "function", "function": {"name": "calculator", "arguments": ""}}]}),
    _chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"expres'}}]}),
    _chunk({"tool_calls": [{"index": 0, "function": {"arguments": 'sion": "2+2"}'}}]}),
    _chunk({}, "tool_calls"),
]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/embeddings"):
            data = {"object": "list", "model": "e", "data": [{"object": "embedding", "index": i, "embedding": [0.1, 0.2]} for i, _ in enumerate(body["input"])]}
            return self._json(data)
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for c in STREAM:
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._json({"id": "x", "object": "chat.completion", "created": 0, "model": "m",
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hello"}}]})

    def _json(self, d):
        raw = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture(scope="module")
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def test_plain_chat(server):
    assert LLMClient("fake", server, "m", None).chat([{"role": "user", "content": "hi"}]).content == "hello"


def test_streamed_tool_call_deltas_are_assembled(server):
    msg = LLMClient("fake", server, "m", None).chat([{"role": "user", "content": "2+2"}], stream_cb=lambda s: None)
    assert len(msg.tool_calls) == 1
    tc = msg.tool_calls[0]
    assert (tc.id, tc.name, json.loads(tc.arguments)) == ("call_1", "calculator", {"expression": "2+2"})


def test_embeddings(server):
    assert LLMClient("fake", server, "e", None).embed(["a", "b"]) == [[0.1, 0.2], [0.1, 0.2]]


def test_missing_key_skips_provider(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    cfg = {"groq": {"base_url": "http://x", "api_key_env": "GROQ_API_KEY"}}
    assert LLMClient.from_config("groq", "m", cfg) is None
    monkeypatch.setenv("GROQ_API_KEY", "k")
    assert LLMClient.from_config("groq", "m", cfg).label == "groq/m"
