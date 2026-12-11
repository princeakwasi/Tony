import hashlib
import re

import pytest

from jarvis.llm.client import AssistantMessage, ToolCall
from jarvis.llm.embed import Embedder
from jarvis.memory import MemoryStore


class HashEmbed:
    """Deterministic bag-of-words embedding so similarity tests don't need a model."""
    dim = 1024

    def embed(self, texts):
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1.0
            out.append(v)
        return out


class ScriptedLLM:
    """Returns queued AssistantMessages; records the requests it received."""
    def __init__(self, replies, label="fake/model"):
        self.replies = list(replies)
        self.label = label
        self.calls = []

    def chat(self, messages, tools=None, stream_cb=None, temperature=0.3, json_mode=False):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools, "json_mode": json_mode})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        if isinstance(r, str):
            r = AssistantMessage(content=r)
        if stream_cb and r.content:
            for i in range(0, len(r.content), 5):
                stream_cb(r.content[i : i + 5])
        r.provider, r.model = self.label.split("/")
        return r


def call(name, args="{}", id="c1"):
    return AssistantMessage(tool_calls=[ToolCall(id, name, args)])


@pytest.fixture
def embedder():
    return Embedder(HashEmbed())


@pytest.fixture
def memory(embedder):
    m = MemoryStore(":memory:", embedder)
    yield m
    m.close()


@pytest.fixture(autouse=True)
def _no_personal_settings(tmp_path, monkeypatch):
    """Tests must not pick up a real ~/.jarvis/config.yaml."""
    monkeypatch.setenv("JARVIS_USER_CONFIG", str(tmp_path / "personal-config.yaml"))


@pytest.fixture(autouse=True)
def _no_real_desktop(tmp_path, monkeypatch):
    """Tests must not write draft text files to a real Desktop."""
    monkeypatch.setattr("jarvis.skills.blog.desktop_dir", lambda: tmp_path / "Desktop")


@pytest.fixture(autouse=True)
def _no_real_log_file(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_LOG_FILE", str(tmp_path / "tony.log"))


@pytest.fixture(autouse=True)
def _no_real_browser_window(monkeypatch):
    """Tests must never start a real Edge/Chrome (sharing, music, sign-in pages): it is slow and not theirs to open."""
    import jarvis.integrations.browser as br

    def blocked(*a, **k):
        raise br.BrowserError("no real browser in tests")
    monkeypatch.setattr(br, "launch_edge", blocked)
    monkeypatch.setattr(br, "debug_port_up", lambda port: False)
    monkeypatch.setattr(br, "install_chromium", lambda runner=None: "no downloads in tests")


@pytest.fixture(autouse=True)
def _no_real_installs(monkeypatch):
    """Tests must never pip-install anything for real (a test that wants an install passes its own runner)."""
    import jarvis.parts as parts
    real = parts.install

    def guarded(specs, runner=None, python=None, timeout=900):
        if runner is None:
            return [], {s: "no installs in tests" for s in specs}
        return real(specs, runner=runner, python=python, timeout=timeout)
    monkeypatch.setattr(parts, "install", guarded)
    monkeypatch.setattr(parts, "_failed", {})
