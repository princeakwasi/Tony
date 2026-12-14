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
def _no_speech_hints(monkeypatch):
    monkeypatch.setattr("jarvis.speech._HINTS", None)


@pytest.fixture(autouse=True)
def _no_real_search_keys(monkeypatch):
    """Tests never use a real Brave/Firecrawl key (from the environment or a Jarvis .env)."""
    monkeypatch.setattr("jarvis.skills.web.JARVIS_ENVS", ())

    import jarvis.skills.web as web

    def no_browser_search(*a, **k):
        raise RuntimeError("no browser search in tests")
    no_browser_search.real = web.browser_search            # for the tests of the Edge search itself
    monkeypatch.setattr(web, "browser_search", no_browser_search)
    for name in ("BRAVE_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(name, raising=False)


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
    monkeypatch.setattr(br, "chrome_path", lambda configured="": None)    # no real Chrome found unless a test says so
    monkeypatch.setattr(br, "find_edge", lambda configured="": None)
    monkeypatch.setitem(br._NOTICE, "say", None)                          # no runtime from an earlier test
    monkeypatch.setitem(br._NOTICE, "pending", "")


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


@pytest.fixture(autouse=True)
def _no_real_local_ai(monkeypatch):
    """Tests must never probe a real Ollama, install it or download a model. By default it looks fully set up (so
    self-repair finds nothing there); tests of jarvis.local_ai set their own state."""
    import jarvis.local_ai as la
    monkeypatch.setattr(la, "state", lambda cfg, **k: {"installed": True, "running": True, "model": True})
    real = la.install

    def guarded(runner=None):
        if runner is None:
            raise RuntimeError("no installs in tests")
        return real(runner=runner)
    monkeypatch.setattr(la, "install", guarded)
    monkeypatch.setattr(la, "start", lambda cfg: False)


@pytest.fixture(autouse=True)
def _no_real_location_lookup():
    """Tests must not ask a real IP-location service where this machine is: by default it 'can't be told'. Tests of
    the guess clear this and fake the web replies."""
    import time

    from jarvis import location
    from jarvis.skills import weather
    weather._GUESS.update(place="", at=time.time() + 10 ** 9)
    saved = location.IS_WINDOWS
    location.IS_WINDOWS = False             # never ask a real Windows for the laptop's location
    location._LAPTOP.clear()
    location._NAMES.clear()
    yield
    weather._GUESS.clear()
    location.IS_WINDOWS = saved
    location._LAPTOP.clear()
    location._NAMES.clear()


READ_ONLY_GIT = {"rev-parse", "status", "diff", "log", "show", "ls-files", "remote", "config", "branch", "rev-list",
                 "merge-base", "describe", "cat-file", "fetch", "ls-remote", "symbolic-ref", "for-each-ref"}


@pytest.fixture(autouse=True)
def _never_change_this_checkout(monkeypatch):
    """Tests must never stash, reset, pull or merge in the real checkout Tony runs from. (repair.background() once
    found the developer's uncommitted work as 'hand-edited files' and stashed it, as it should on a real laptop.)
    Tests of the updater use their own temporary repositories, which are unaffected."""
    from pathlib import Path

    import jarvis
    import jarvis.updater as up
    real_root = Path(jarvis.__file__).resolve().parents[1]
    real = up.git

    def guarded(root, *args, **kw):
        sub = next((a for a in args if not a.startswith("-") and "=" not in a), "")
        if Path(root).resolve() == real_root and sub not in READ_ONLY_GIT:
            return 1, f"tests may not run 'git {sub}' in the real checkout"
        return real(root, *args, **kw)
    monkeypatch.setattr(up, "git", guarded)
    real_aside = up.set_aside_local_edits

    def aside(root, files):
        if Path(root).resolve() == real_root:
            return {"ok": False, "reason": "tests may not set aside edits in the real checkout"}
        return real_aside(root, files)
    monkeypatch.setattr(up, "set_aside_local_edits", aside)


@pytest.fixture(autouse=True)
def _no_leftover_telegram(monkeypatch):
    """Each test starts without a Telegram token or a 'current' bot left by an earlier one. (A token leaked into the
    environment plus a leftover fake bot let a self-repair pass 'restart the Telegram link': its poller then spun
    against the fake API for the rest of the run and ate all the memory.)"""
    import jarvis.integrations.telegram as tg
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    tg.CURRENT = None


@pytest.fixture(autouse=True)
def _no_blogger_retry_wait(tmp_path, monkeypatch):
    """A faked Blogger failure is retried once in real life after a few seconds; tests don't wait, and a saved
    Blogger report never lands in a real Documents folder."""
    monkeypatch.setattr("jarvis.skills.blog.RETRY_WAIT", 0)
    monkeypatch.setattr("jarvis.skills.blog.report_folder", lambda: tmp_path / "Tony Reports")
