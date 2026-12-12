import json
import time

import httpx
import pytest

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.agent import Agent
from jarvis.app import App
from jarvis.approval import ApprovalPolicy
from jarvis.integrations.web import DashboardServer
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.skills import SkillContext, SkillRegistry


def make_app(memory, embedder, replies, approval="actions"):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
    cfg = {"approval": {"mode": approval}}
    ctx = SkillContext(config=cfg, memory=memory, router=router)
    reg = SkillRegistry.discover(ctx, embedder)
    ctx.registry = reg
    agent = Agent(router, reg, memory, confirm=channels.confirm, top_k_skills=40, learn=False)
    agent.approval = ApprovalPolicy(approval)
    return App(cfg, router, embedder, memory, reg, agent)


@pytest.fixture
def server(memory, embedder):
    app = make_app(memory, embedder, ["Hello from Tony."])
    srv = DashboardServer(app, "127.0.0.1", 0)
    srv.start()
    yield srv, app
    srv.stop()


def get(srv, path):
    return httpx.get(srv.url + path, timeout=5).json()


def post(srv, path, body):
    return httpx.post(srv.url + path, json=body, timeout=5).json()


def wait_for(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_serves_the_page(server):
    srv, _ = server
    r = httpx.get(srv.url + "/", timeout=5)
    assert r.status_code == 200 and "<title>Tony</title>" in r.text and "Message Tony" in r.text


def test_state_reflects_real_data(server):
    srv, app = server
    personal(app.memory).add_task("submit visa", priority="high")
    app.memory.upsert_fact("User lives in Kumasi.")
    s = get(srv, "/api/state")
    assert s["name"] and s["approval"] == "actions" and s["skills"] > 100
    assert any(t["title"] == "submit visa" and t["priority"] == "high" for t in s["tasks"])
    assert any("Kumasi" in f["text"] for f in s["facts"])
    assert {p["name"] for p in s["providers"]} == {"groq","gemini","openrouter","ollama"}
    assert any(c["name"] == "web search" and c["on"] for c in s["capabilities"])


def test_chat_turn_runs_and_returns_answer(server):
    srv, _ = server
    tid = post(srv, "/api/chat", {"message": "hi"})["turn_id"]
    done = wait_for(lambda: (lambda t: t if t["status"] in ("done", "error") else None)(get(srv, "/api/turn?id=" + tid)))
    assert done["status"] == "done" and done["answer"] == "Hello from Tony."


def test_empty_message_rejected(server):
    srv, _ = server
    assert httpx.post(srv.url + "/api/chat", json={"message": "  "}, timeout=5).status_code == 400


def test_approval_dialog_flow_decline(memory, embedder):
    # a risky tool must surface as a pending confirm; declining stops it
    app = make_app(memory, embedder, [call("run_shell", '{"command": "rm -rf /tmp/old-stuff"}'), "Okay, I won't."])
    srv = DashboardServer(app, "127.0.0.1", 0)
    srv.start()
    try:
        tid = post(srv, "/api/chat", {"message": "delete my old stuff"})["turn_id"]
        pending = wait_for(lambda: (lambda t: t["pending"] if t.get("pending") else None)(get(srv, "/api/turn?id=" + tid)))
        assert pending["kind"] == "confirm" and "rm -rf /tmp/old-stuff" in pending["text"]
        assert post(srv, "/api/respond", {"turn_id": tid, "value": False})["ok"] is True
        done = wait_for(lambda: (lambda t: t if t["status"] == "done" else None)(get(srv, "/api/turn?id=" + tid)))
        assert done["answer"] == "Okay, I won't."
    finally:
        srv.stop()


def test_approval_dialog_flow_allow(memory, embedder, tmp_path):
    app = make_app(memory, embedder, [call("write_file", json.dumps({"path": "note.txt", "content": "hi"})), "Saved it."])
    app.cfg["files"] = {"allowed_dirs": [str(tmp_path)]}
    srv = DashboardServer(app, "127.0.0.1", 0)
    srv.start()
    try:
        tid = post(srv, "/api/chat", {"message": "save note.txt with hi"})["turn_id"]
        wait_for(lambda: get(srv, "/api/turn?id=" + tid).get("pending"))
        post(srv, "/api/respond", {"turn_id": tid, "value": True})
        done = wait_for(lambda: (lambda t: t if t["status"] == "done" else None)(get(srv, "/api/turn?id=" + tid)))
        assert done["answer"] == "Saved it." and (tmp_path / "note.txt").read_text() == "hi"
    finally:
        srv.stop()


def test_unknown_turn_404(server):
    srv, _ = server
    assert httpx.get(srv.url + "/api/turn?id=nope", timeout=5).status_code == 404


def test_respond_to_non_awaiting_is_noop(server):
    srv, _ = server
    assert post(srv, "/api/respond", {"turn_id": "nope", "value": True})["ok"] is False


def test_hud_theme_served(server):
    srv, _ = server
    clean = httpx.get(srv.url + "/", timeout=5).text
    hud = httpx.get(srv.url + "/?theme=hud", timeout=5).text
    assert "Message Tony" in clean and "theme=hud" not in clean  # default is clean
    assert "SYSTEMS //" in hud.upper() and "HEY " in hud.upper() and "CLEAN VIEW" in hud.upper() and "HOLD TO TALK" in hud.upper()
    assert "speechSynthesis" in clean and "speechSynthesis" in hud  # both can talk back in the browser


def test_state_has_system_and_log(server):
    srv, app = server
    tid = post(srv, "/api/chat", {"message": "hi"})["turn_id"]
    wait_for(lambda: (lambda t: t if t["status"] in ("done", "error") else None)(get(srv, "/api/turn?id=" + tid)))
    s = get(srv, "/api/state")
    assert "system" in s and "log" in s
    # system is a dict when psutil is present, or None if not — both acceptable
    assert s["system"] is None or {"cpu", "mem_pct", "disk_pct"} <= set(s["system"])


def _run_dashboard_once(monkeypatch, app):
    """Run web.run_service until its first idle sleep, then stop it like Ctrl-C."""
    import jarvis.integrations.web as web

    def stop_on_sleep(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(time, "sleep", stop_on_sleep)

    class FakeRuntime:
        last = None

        def __init__(self, app, outputs):
            self.outputs = outputs
            FakeRuntime.last = self

        def start(self):
            pass

        def stop(self):
            pass
    monkeypatch.setattr("jarvis.runtime.Runtime", FakeRuntime)
    app._runtime_cls = FakeRuntime
    app.cfg["dashboard"] = {"host": "127.0.0.1", "port": 0}
    return web.run_service(app, open_browser=False)


def test_a_failing_shutdown_step_never_turns_a_restart_into_a_stop(monkeypatch, memory, embedder):
    # after an update Tony exits with RESTART and the launcher starts him again; any other exit code prints
    # "Tony has stopped". One cleanup step raising used to skip the rest AND lose the RESTART code.
    import jarvis.integrations.web as web
    from jarvis import updater
    app = make_app(memory, embedder, ["hi"])
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("TONY_CHILD", "1")
    monkeypatch.setattr(updater, "repo_root", lambda: None)          # no real update checks
    monkeypatch.setattr(time, "sleep", lambda _: app.restart())      # "restart yourself" as soon as it's running
    stopped = []

    class FakeRuntime:
        def __init__(self, app, outputs):
            pass

        def start(self):
            pass

        def stop(self):
            stopped.append("runtime")
            raise RuntimeError("a background job wouldn't stop")
    monkeypatch.setattr("jarvis.runtime.Runtime", FakeRuntime)

    def bad_browser(app):
        stopped.append("browser")
        raise OSError("Edge went away")
    monkeypatch.setattr("jarvis.app.close_browser", bad_browser)
    ended = []
    app.agent.end_current_session = lambda: ended.append(1)
    app.cfg["dashboard"] = {"host": "127.0.0.1", "port": 0}
    assert web.run_service(app, open_browser=False) == updater.RESTART
    assert stopped == ["runtime", "browser"] and ended == [1]


class FakeBot:
    def __init__(self, paired=()):
        self.started = self.stopped = False
        self.pair_code = "123456"
        self._paired = list(paired)

    def chats(self):
        return self._paired

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def say(self, *a, **k):
        pass


def test_dashboard_starts_telegram_when_token_set(monkeypatch, memory, embedder, capsys):
    import jarvis.integrations.web as web
    app = make_app(memory, embedder, ["hi"])
    bot = FakeBot()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setattr("jarvis.integrations.telegram.from_env", lambda a: bot)
    assert _run_dashboard_once(monkeypatch, app) == 0
    assert bot.started and bot.stopped
    outs = app._runtime_cls.last.outputs
    assert bot in outs and any(isinstance(o, web.WebOutput) for o in outs)  # alerts go to the phone and the browser
    assert "/pair 123456" in capsys.readouterr().out


def test_dashboard_without_token_skips_telegram(monkeypatch, memory, embedder, capsys):
    app = make_app(memory, embedder, ["hi"])
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    called = []
    monkeypatch.setattr("jarvis.integrations.telegram.from_env", lambda a: called.append(1))
    assert _run_dashboard_once(monkeypatch, app) == 0
    assert not called and "Telegram" not in capsys.readouterr().out


def test_second_launch_opens_the_running_dashboard(monkeypatch, memory, embedder, server, capsys):
    import jarvis.integrations.web as web
    srv, _ = server
    app2 = make_app(memory, embedder, ["hi"])
    app2.cfg["dashboard"] = {"host": "127.0.0.1", "port": srv.port}  # port already taken by a running Tony
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    assert web.run_service(app2) == web.ALREADY_RUNNING
    assert opened == [srv.url] and "already running" in capsys.readouterr().out


def test_state_carries_voice_preferences(server):
    srv, app = server
    app.cfg["voice"] = {"browser_voices": ["Christopher", "Guy"], "pitch": 0.8, "rate": 0.95}
    assert get(srv, "/api/state")["voice"] == {"voices": ["Christopher", "Guy"], "pitch": 0.8, "rate": 0.95}


def test_static_sounds_served_and_nothing_else(server):
    srv, _ = server
    r = httpx.get(srv.url + "/static/sounds/ambient.mp3", timeout=5)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and len(r.content) > 100_000
    for bad in ("/static/../web.py", "/static/sounds/../../web.py", "/static/%2e%2e/web.py", "/static/web.py",
                "/static/sounds/nope.mp3", "/static/sounds/x.exe"):
        assert httpx.get(srv.url + bad, timeout=5).status_code == 404, bad


def test_state_carries_boot_settings(server):
    srv, app = server
    b = get(srv, "/api/state")["boot"]
    assert b["enabled"] and b["full"] == "always" and b["music"] and b["clap"] and "tony" in b["wake_words"]
    assert b["claps"] == 1  # a single clap powers up by default
    assert b["sound"] == "original"  # the original Jarvis start-up clip by default
    app.cfg["dashboard"] = {"boot": {"enabled": False, "wake_words": ["jarvis"]}}
    b = get(srv, "/api/state")["boot"]
    assert not b["enabled"] and b["wake_words"] == ["jarvis"]


def test_transcribe_endpoint_for_hold_space_talk(server, monkeypatch):
    srv, _ = server
    import jarvis.speech as speech
    seen = {}

    def fake(audio, filename, cfg, **kw):
        seen.update(n=len(audio), filename=filename)
        return "What's the weather in Kumasi?"

    monkeypatch.setattr(speech, "transcribe", fake)
    r = httpx.post(srv.url + "/api/transcribe", content=b"x" * 2000,
                   headers={"Content-Type": "audio/webm;codecs=opus"}, timeout=5)
    assert r.json() == {"text": "What's the weather in Kumasi?"} and seen == {"n": 2000, "filename": "voice.webm"}

    def broken(audio, filename, cfg, **kw):
        raise speech.TranscriptionError("groq: GROQ_API_KEY not set")

    monkeypatch.setattr(speech, "transcribe", broken)
    r = httpx.post(srv.url + "/api/transcribe", content=b"x" * 10, headers={"Content-Type": "audio/webm"}, timeout=5)
    assert r.status_code == 502 and "GROQ_API_KEY" in r.json()["error"]
    assert httpx.post(srv.url + "/api/transcribe", content=b"", timeout=5).status_code == 400


def test_dashboard_task_buttons_tick_and_remove_without_the_model(server):
    srv, app = server
    pd = personal(app.memory)
    a, b = pd.add_task("Send love quote to girlfriend"), pd.add_task("Buy airtime")
    post = lambda body: httpx.post(srv.url + "/api/task", json=body, timeout=5)
    assert post({"id": a, "action": "delete"}).json() == {"ok": True}
    assert post({"id": b, "action": "done"}).json() == {"ok": True}
    assert get(srv, "/api/state")["tasks"] == []
    assert post({"id": 999, "action": "delete"}).json() == {"ok": False}
    assert post({"id": "x", "action": "delete"}).status_code == 400 and post({"id": a, "action": "boom"}).status_code == 400
    hud = httpx.get(srv.url + "/?theme=hud", timeout=5).text
    assert 'data-act="delete"' in hud and "/api/task" in hud


def test_live_transcription_fails_fast_and_tries_the_backup_model(monkeypatch):
    import sys
    import types

    import pytest

    from jarvis import speech
    tried = []

    class Transcriptions:
        def create(self, model, file, **kw):
            tried.append(model)
            if model == "whisper-large-v3":
                raise RuntimeError("Error code: 429 - rate limit reached")
            return types.SimpleNamespace(text="what's the weather")

    class OpenAI:
        def __init__(self, timeout, max_retries, **k):
            assert timeout == 15 and max_retries == 0
            self.audio = types.SimpleNamespace(transcriptions=Transcriptions())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=OpenAI))
    monkeypatch.setenv("GROQ_API_KEY", "x")
    cfg = {"providers": {"groq": {"base_url": "u", "api_key_env": "GROQ_API_KEY"}}}
    assert speech.transcribe(b"a", "v.webm", cfg, timeout=15, allow_local=False) == "what's the weather"
    assert tried == ["whisper-large-v3", "whisper-large-v3-turbo"]   # the full model (accents) first

    class Down(Transcriptions):
        def create(self, model, file, **kw):
            raise RuntimeError("Error code: 401 - invalid api key")
    OpenAI.__init__ = lambda self, timeout, max_retries, **k: setattr(self, "audio", types.SimpleNamespace(transcriptions=Down()))
    with pytest.raises(speech.TranscriptionError, match="401"):
        speech.transcribe(b"a", "v.webm", cfg, timeout=15, allow_local=False)   # no slow local fallback while talking
