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


# ---- "too big for this machine": Ollama refuses when the memory FREE right now is short --------------------------

class InternalServerError(Exception):
    pass


def refused(need="2.7 GiB", free="1.9 GiB"):
    return InternalServerError("Error code: 500 - {'error': {'message': 'model requires more system memory "
                               f"({need}) than is available ({free})', 'type': 'api_error'}}}}")


def client_for(model, outcomes):
    c, calls = fake_client(outcomes)
    c.model = model
    return c, calls


@pytest.fixture
def ollama(monkeypatch):
    """A pretend Ollama: what it holds in memory, what it unloads, what's installed, what gets downloaded."""
    from jarvis import local_ai
    from jarvis.llm import router
    import threading
    st = {"loaded": [], "unloaded": [], "pulled": [], "models": [m for m in MODELS if "14b" not in m["name"]],
          "gate": threading.Event()}
    st["gate"].set()
    monkeypatch.setattr(router, "ollama_loaded", lambda base="": [{"name": n, "gb": 1.0} for n in st["loaded"]])

    def unload(name, base=""):
        st["unloaded"].append(name)
        st["loaded"].remove(name)
        return True
    monkeypatch.setattr(router, "ollama_unload", unload)
    monkeypatch.setattr(C, "ollama_models", lambda base: st["models"])
    monkeypatch.setattr(C, "ram_bytes", lambda: 12 * GB)
    monkeypatch.setattr(C, "free_memory_now", lambda: 0)
    monkeypatch.setattr(local_ai, "disk_free_gb", lambda: 50.0)

    def post(url, json=None, timeout=None):
        st["gate"].wait(5)                       # a real download takes minutes
        st["pulled"].append(json["model"])
        st["models"].append({"name": json["model"], "size": int(1.0 * GB)})
        return type("R", (), {"status_code": 200, "json": lambda self: {"status": "success"}})()
    monkeypatch.setattr("httpx.post", post)
    C.FETCHING.clear()
    yield st
    C.FETCHING.clear()


def test_reads_ollamas_memory_refusal():
    assert C.memory_refusal(str(refused())) == (int(2.7 * GB), int(1.9 * GB))
    assert C.memory_refusal("model requires more system memory (900.0 MiB) than is available (512.0 MiB)") == \
        (900 * 2**20, 512 * 2**20)
    assert C.memory_refusal("llama runner: unable to allocate CPU buffer") == (0, 0)
    assert C.memory_refusal("model 'x' not found") is None


def test_picks_the_biggest_installed_model_that_fits_the_free_memory():
    models = MODELS + [{"name": "qwen2.5:1.5b-instruct", "size": int(1.0 * GB)}]
    assert C.fits_now("qwen2.5:3b-instruct", models, int(1.9 * GB)) == "qwen2.5:1.5b-instruct"
    assert C.fits_now("qwen2.5:3b-instruct", models, int(1.0 * GB)) is None
    assert C.fits_now("qwen2.5vl:3b", models, int(9 * GB)) is None           # vision never falls to a text model


def test_lets_go_of_other_local_models_then_loads_the_usual_one(ollama):
    ollama["loaded"] = ["qwen2.5vl:3b", "nomic-embed-text:latest"]
    c, calls = client_for("qwen2.5:3b-instruct", [refused(), "hello"])
    out = c.chat([{"role": "user", "content": "hi"}])
    assert out.content == "hello" and out.model == "qwen2.5:3b-instruct"
    assert calls == ["qwen2.5:3b-instruct", "qwen2.5:3b-instruct"]
    assert sorted(ollama["unloaded"]) == ["nomic-embed-text:latest", "qwen2.5vl:3b"]


def test_a_smaller_installed_model_answers_for_now_only(ollama):
    ollama["models"].append({"name": "qwen2.5:1.5b-instruct", "size": int(1.0 * GB)})
    c, calls = client_for("qwen2.5:3b-instruct", [refused(), "small answer", "usual answer"])
    out = c.chat([{"role": "user", "content": "hi"}])
    assert out.content == "small answer" and out.model == "qwen2.5:1.5b-instruct"
    assert calls == ["qwen2.5:3b-instruct", "qwen2.5:1.5b-instruct"] and not C.OLLAMA_RESOLVED
    assert c.chat([{"role": "user", "content": "hi"}]).content == "usual answer"   # memory freed: the usual one again
    assert calls[-1] == "qwen2.5:3b-instruct"


def test_nothing_fits_downloads_a_small_one_once_and_says_so(ollama):
    import time
    ollama["gate"].clear()
    c, calls = client_for("qwen2.5:3b-instruct", [refused(), refused()])
    with pytest.raises(C.LocalMemoryError) as e:
        c.chat([{"role": "user", "content": "hi"}])
    assert "needs 2.7 GB free memory, only 1.9 GB free now" in str(e.value)
    assert "downloading the smaller qwen2.5:1.5b-instruct" in str(e.value) and len(str(e.value)) < 140
    c, _ = client_for("qwen2.5:3b-instruct", [refused()])      # asked again while it downloads: not started twice
    with pytest.raises(C.LocalMemoryError, match="downloading"):
        c.chat([{"role": "user", "content": "hi"}])
    ollama["gate"].set()
    for _ in range(100):
        if C.FETCHING["qwen2.5:1.5b-instruct"]["state"] == "done":
            break
        time.sleep(0.02)
    assert ollama["pulled"] == ["qwen2.5:1.5b-instruct"]
    # the next message: the small one is installed now and answers
    c2, calls2 = client_for("qwen2.5:3b-instruct", [refused(), "from the small one"])
    assert c2.chat([{"role": "user", "content": "hi"}]).content == "from the small one"
    assert calls2[-1] == "qwen2.5:1.5b-instruct" and ollama["pulled"] == ["qwen2.5:1.5b-instruct"]


def test_very_little_free_memory_or_disk_says_what_helps(ollama, monkeypatch):
    from jarvis import local_ai
    c, _ = client_for("qwen2.5:3b-instruct", [refused(free="0.5 GiB")])
    with pytest.raises(C.LocalMemoryError, match="closing some programs or browser tabs"):
        c.chat([{"role": "user", "content": "hi"}])
    monkeypatch.setattr(local_ai, "disk_free_gb", lambda: 1.0)
    c, _ = client_for("qwen2.5:3b-instruct", [refused()])
    with pytest.raises(C.LocalMemoryError, match="closing some programs"):
        c.chat([{"role": "user", "content": "hi"}])
    assert ollama["pulled"] == [] and C.FETCHING["qwen2.5:1.5b-instruct"]["why"] == "not enough free disk space"


def test_plain_words_when_the_offline_model_doesnt_fit():
    from conftest import ScriptedLLM
    from jarvis.llm.router import Router
    err = C.LocalMemoryError("needs 2.7 GB free memory, only 1.9 GB free now; downloading the smaller "
                             "qwen2.5:1.5b-instruct (~1 GB) to use instead")
    llm = ScriptedLLM([err, err], label="ollama/qwen2.5:3b-instruct")
    r = Router({"chat": [llm]})
    r.sleep = lambda s: None
    with pytest.raises(Exception) as e:
        r.chat("chat", [{"role": "user", "content": "x"}])
    msg = e.value.friendly
    assert "my offline model: needs 2.7 GB free memory, only 1.9 GB free now" in msg and "downloading" in msg
    assert len(llm.calls) == 1                     # not retried at once: a second later frees no memory
