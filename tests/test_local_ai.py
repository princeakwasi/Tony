"""Tony sets up his own local AI (Ollama + its embedding model) when it's missing, stopped or switched off, and
switches meaning-matching back on, including for facts saved while it was off."""
from types import SimpleNamespace

import pytest

from conftest import HashEmbed
from jarvis import local_ai, repair
from jarvis.llm.embed import Embedder
from jarvis.memory.store import MemoryStore

REAL_PULL = local_ai.pull
CFG = {"embeddings": {"provider": "ollama", "model": "nomic-embed-text"},
       "providers": {"ollama": {"base_url": "http://localhost:11434/v1"}}}


class Flaky(HashEmbed):
    """An embedding backend that is down until switched on (Ollama not there yet)."""
    def __init__(self):
        super().__init__()
        self.up, self.calls = False, 0

    def embed(self, texts):
        self.calls += 1
        if not self.up:
            raise ConnectionError("Connection refused")
        return super().embed(texts)


class Machine:
    """A pretend computer: what's installed / running / downloaded, changed by the setup steps."""
    def __init__(self, monkeypatch, installed=False, running=False, model=False, system="Windows", backend=None,
                 free=50.0):
        self.s = {"installed": installed, "running": running, "model": model}
        self.log, self.backend = [], backend
        monkeypatch.setattr(local_ai, "disk_free_gb", lambda: free)
        monkeypatch.setattr(local_ai, "state", lambda cfg, **k: dict(self.s))
        monkeypatch.setattr(local_ai, "_system", lambda: system)
        monkeypatch.setattr(local_ai, "install", self.install)
        monkeypatch.setattr(local_ai, "start", self.start)

    def install(self, runner=None):
        self.log.append("install")
        self.s["installed"] = True
        return "Ollama installed"

    def start(self, cfg):
        self.log.append("start")
        self.s["running"] = True
        return True

    def post(self, url, json=None, timeout=None):
        self.log.append(("pull", url, json["model"]))
        self.s["model"] = True
        if self.backend is not None:
            self.backend.up = True
        return SimpleNamespace(status_code=200, json=lambda: {"status": "success"})


@pytest.fixture
def app(tmp_path):
    backend = Flaky()
    emb = Embedder(backend)
    mem = MemoryStore(":memory:", emb)
    a = SimpleNamespace(cfg=CFG, embedder=emb, memory=mem, registry=None)
    yield a, backend
    mem.close()


def problem(a):
    return [p for p in repair.find(a, ctx=SimpleNamespace()) if p.id == "local_ai.missing"]


def test_nothing_to_do_when_set_up(app):
    a, backend = app
    backend.up = True
    assert not problem(a)


def test_not_installed_installs_starts_downloads_and_switches_on(app, monkeypatch):
    a, backend = app
    m = Machine(monkeypatch, backend=backend)
    a.memory.upsert_fact("User's sister is called Ama.")       # saved while meaning-matching is off: no vector
    assert a.memory._all_facts()[0]["embedding"] is None
    [p] = problem(a)
    assert "isn't installed" in p.what and "keywords only" in p.what
    assert p.safe and "install Ollama" in p.fix and "nomic-embed-text" in p.fix
    monkeypatch.setattr(local_ai, "pull", lambda cfg, model, post=None: REAL_PULL(cfg, model, m.post))
    [r] = repair.fix([p])
    assert r["ok"], r
    assert m.log[:2] == ["install", "start"]
    assert m.log[2] == ("pull", "http://localhost:11434/api/pull", "nomic-embed-text")
    assert a.embedder.available and "meaning-matching back on" in r["did"]
    import time
    for _ in range(100):                                        # the facts catch up in the background
        if a.memory._all_facts()[0]["embedding"]:
            break
        time.sleep(0.02)
    assert a.memory._all_facts()[0]["embedding"]


def test_installed_and_running_only_downloads_the_model(app, monkeypatch):
    a, backend = app
    m = Machine(monkeypatch, installed=True, running=True, backend=backend)
    [p] = problem(a)
    assert "missing its nomic-embed-text model" in p.what and "install" not in p.fix
    monkeypatch.setattr(local_ai, "pull", lambda cfg, model, post=None: REAL_PULL(cfg, model, m.post))
    assert repair.fix([p])[0]["ok"]
    assert "install" not in m.log and "start" not in m.log


def test_switched_off_after_a_hiccup_is_switched_back_on(app, monkeypatch):
    a, backend = app
    Machine(monkeypatch, installed=True, running=True, model=True)
    assert a.embedder.embed_one("hello") is None and not a.embedder.available   # Ollama was down at start-up
    backend.up = True                                                            # ...and is fine now
    [p] = problem(a)
    assert "switched itself off" in p.what and p.fix == "switch my meaning-matching back on"
    assert repair.fix([p])[0]["ok"] and a.embedder.available


def test_switch_on_really_asks_the_model_not_the_cache(app):
    a, backend = app
    backend.up = True
    assert a.embedder.switch_on()
    n = backend.calls
    backend.up = False
    assert not a.embedder.switch_on() and backend.calls == n + 1


def test_a_failure_is_remembered_and_not_retried_by_himself(app, monkeypatch):
    a, backend = app
    Machine(monkeypatch, installed=True, running=True, backend=backend)

    def no_internet(cfg, model, post=None):
        raise RuntimeError("Ollama couldn't download nomic-embed-text: no internet")
    monkeypatch.setattr(local_ai, "pull", no_internet)
    [p] = problem(a)
    r = repair.fix([p])[0]
    assert not r["ok"] and "no internet" in r["why"]
    [again] = problem(a)
    assert not again.safe                          # background won't repeat a 1 GB attempt every 30 minutes
    assert again.fixable and "no internet" in again.you   # but "fix yourself" still tries


def test_low_disk_stops_before_installing(app, monkeypatch):
    a, _ = app
    m = Machine(monkeypatch)
    with pytest.raises(RuntimeError, match="GB is free"):
        local_ai.setup(a, free_gb=lambda: 1.5)
    assert "install" not in m.log


def test_ollama_needs_room_for_its_real_size_and_leaves_the_disk_healthy(app, monkeypatch):
    # Ollama's own docs: at least 4 GB installed on Windows, plus its ~1.5 GB installer. The old rule (4 GB free)
    # could fill the laptop's disk, and a full C: drive makes Windows and Tony fail.
    a, _ = app
    m = Machine(monkeypatch, free=9.0)
    with pytest.raises(RuntimeError, match="9.0 GB is free"):
        local_ai.setup(a)
    assert "install" not in m.log
    assert local_ai.room_to_install(13.9) and not local_ai.room_to_install(14.0)


def test_too_little_room_is_said_once_and_never_attempted_by_himself(app, monkeypatch):
    a, backend = app
    m = Machine(monkeypatch, free=10.0, backend=backend)
    [p] = problem(a)
    assert not p.fixable and "haven't installed it" in p.what and "10.0 GB" in p.what and "free up space" in p.you
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: repair._local_ai(app))
    said = []
    repair.background(a, said.append)
    assert m.log == [] and not local_ai.failed_lately(a.memory)
    assert any("haven't installed it" in t for t in said)


def test_model_download_needs_some_room_too(app, monkeypatch):
    a, backend = app
    m = Machine(monkeypatch, installed=True, running=True, backend=backend, free=1.0)
    monkeypatch.setattr(local_ai, "pull", lambda cfg, model, post=None: REAL_PULL(cfg, model, m.post))
    with pytest.raises(RuntimeError, match="too little to download"):
        local_ai.setup(a)
    assert not any(isinstance(x, tuple) and x[0] == "pull" for x in m.log)


def test_testing_the_model_never_switches_embeddings_on_meanwhile(app):
    # switch_on used to switch embeddings on BEFORE asking the model: while a stuck Ollama was being tested,
    # every message the user sent waited on it too
    a, backend = app
    seen = []
    real = backend.embed

    def watching(texts):
        seen.append(a.embedder.available)
        return real(texts)
    backend.embed = watching
    a.embedder._disabled = True
    assert not a.embedder.switch_on() and seen == [False] and not a.embedder.available
    backend.up = True
    assert a.embedder.switch_on() and seen == [False, False] and a.embedder.available


def test_embeddings_go_in_small_batches_with_a_short_timeout():
    from jarvis.llm import embed
    from jarvis.llm.router import build_embedder
    sizes = []

    class Count(HashEmbed):
        def embed(self, texts):
            sizes.append(len(texts))
            return super().embed(texts)
    e = Embedder(Count())
    assert len(e.embed([f"skill number {i} does a thing" for i in range(40)])) == 40
    assert sizes == [16, 16, 8] and max(sizes) <= embed.BATCH
    cfg = {"embeddings": {"provider": "ollama", "model": "nomic-embed-text"},
           "providers": {"ollama": {"base_url": "http://localhost:11434/v1", "timeout": 300}}}
    assert build_embedder(cfg)._client.timeout == embed.TIMEOUT == 30.0   # not Ollama's 300 s chat timeout
    cfg["embeddings"]["timeout"] = "45"
    assert build_embedder(cfg)._client.timeout == 45.0


def test_catching_up_pauses_between_batches(memory, monkeypatch):
    import time
    for i in range(5):
        memory.db.execute("INSERT INTO facts(text, embedding, source, created, updated) VALUES (?, NULL, 'auto', 'x', "
                          "'x')", (f"fact {i}",))
    memory.db.commit()
    naps = []
    monkeypatch.setattr(time, "sleep", naps.append)
    assert memory.embed_missing_facts(batch=2, pause=0.5) == 5
    assert naps == [0.5, 0.5]


def test_linux_says_how_instead_of_installing(app, monkeypatch):
    a, _ = app
    Machine(monkeypatch, system="Linux")
    [p] = problem(a)
    assert not p.fixable and "ollama.com/install.sh" in p.you


def test_embeddings_not_on_ollama_means_no_check(app):
    a, _ = app
    a.cfg = {"embeddings": {"provider": "gemini", "model": "text-embedding-004"}}
    assert not problem(a)


def test_windows_installs_with_winget_per_user(monkeypatch):
    monkeypatch.setattr(local_ai, "_system", lambda: "Windows")
    from jarvis.integrations import winget
    monkeypatch.setattr(winget, "available", lambda: True)
    seen = []

    def runner(args, **k):
        seen.append(args)
        return SimpleNamespace(returncode=0, stdout="Successfully installed", stderr="")
    assert local_ai.install(runner=runner) == "Ollama installed"
    assert "Ollama.Ollama" in seen[0] and "--scope" in seen[0] and "user" in seen[0]


def test_mac_installs_with_homebrew(monkeypatch):
    monkeypatch.setattr(local_ai, "_system", lambda: "Darwin")
    from jarvis.integrations import brew
    monkeypatch.setattr(brew, "available", lambda: True)
    seen = []

    def runner(args, **k):
        seen.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    local_ai.install(runner=runner)
    assert seen[0][-3:] == ["install", "--formula", "ollama"]


def test_pull_reports_ollamas_own_error():
    bad = lambda url, json=None, timeout=None: SimpleNamespace(status_code=500, json=lambda: {"error": "disk full"})
    with pytest.raises(RuntimeError, match="disk full"):
        REAL_PULL(CFG, "nomic-embed-text", bad)


def test_has_model_ignores_the_tag():
    assert local_ai.has_model(["nomic-embed-text:latest"], "nomic-embed-text")
    assert not local_ai.has_model(["qwen2.5:3b-instruct"], "nomic-embed-text")


def test_missing_facts_get_vectors(memory):
    memory.db.execute("INSERT INTO facts(text, embedding, source, created, updated) VALUES ('User likes jollof', NULL, "
                      "'auto', 'x', 'x')")
    memory.db.commit()
    assert memory.embed_missing_facts() == 1
    assert all(f["embedding"] for f in memory._all_facts())


def test_background_pass_does_it_by_himself_and_says_so(app, monkeypatch):
    a, backend = app
    m = Machine(monkeypatch, backend=backend)
    monkeypatch.setattr(local_ai, "pull", lambda cfg, model, post=None: REAL_PULL(cfg, model, m.post))
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: repair._local_ai(app))   # only this check: the others
                                                    # would act on this checkout's edits or a leftover Telegram bot
    said = []
    repair.background(a, said.append)
    assert m.log[:2] == ["install", "start"] and a.embedder.available
    assert any("Ollama installed" in t and "meaning-matching back on" in t for t in said)


def test_tests_cannot_change_this_checkout():
    from jarvis import updater
    root = updater.repo_root()
    if root is None:
        pytest.skip("not a git checkout")
    code, out = updater.git(root, *updater.GIT_ID, "stash", "push", "-m", "x")
    assert code == 1 and "may not" in out
    assert updater.set_aside_local_edits(root, ["jarvis/repair.py"])["ok"] is False
