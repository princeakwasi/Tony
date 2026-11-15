"""Bugs found by reviewing the last rounds: background files reached nobody; 'I said hi to mum' was read as a
correction; the self-test lost the conversation that asked for it."""
import threading
import time
from types import SimpleNamespace

from jarvis import channels
from jarvis.agent import task as tasks
from jarvis.runtime import Runtime


def test_a_file_from_a_background_job_reaches_the_user():
    sent = []
    out = SimpleNamespace(notify=lambda t, a: None, broadcast_file=lambda p, c: sent.append((p, c)) or "Telegram")
    rt = Runtime.__new__(Runtime)
    rt.outputs = [out, SimpleNamespace(notify=lambda t, a: None)]          # the dashboard inbox takes no files
    channels.set_fallback(rt.send_file)
    got = {}
    try:
        t = threading.Thread(target=lambda: got.update(w=channels.send_file("/x/watch.png", "Earnings")))
        t.start(), t.join()
    finally:
        channels.set_fallback(None)
    assert got["w"] == "Telegram" and sent == [("/x/watch.png", "Earnings")]


def test_a_conversation_still_gets_its_own_file_first():
    here = SimpleNamespace(send_file=lambda p, c: "the dashboard")
    channels.set_fallback(lambda p, c: "Telegram")
    try:
        channels.use(here)
        assert channels.send_file("/x.png") == "the dashboard"
    finally:
        channels.use(None)
        channels.set_fallback(None)


def test_only_clear_complaints_attach_to_the_active_task():
    a = {"asked": "open notepad", "at": time.time()}
    assert tasks.relation("I said hi to my mum yesterday", a, "") == "new"
    assert tasks.relation("I asked my boss for leave, write him an email", a, "new") == "new"
    assert tasks.relation("No, I said the drafts page", a, "") == "correct"
    assert tasks.relation("I said the drafts page", a, "correct") == "correct"
    assert tasks.relation("That isn’t what I wanted", a, "") == "correct"
    assert tasks.relation("you opened the wrong page", a, "new") == "correct"
    old = {"asked": "open notepad", "at": time.time() - 5 * 3600}
    assert tasks.relation("No, I said the drafts page", old, "") == "new"      # hours later: not about that task


def test_the_self_test_sends_its_file_back_to_the_conversation_that_asked(memory, monkeypatch, tmp_path):
    from jarvis import selftest
    from jarvis.skills import SkillContext
    from jarvis.skills.system import SelfTest
    monkeypatch.setattr(selftest, "run", lambda cfg, router, emb: {"passed": 8, "total": 8, "lines": [], "detail": "d"})
    files, said, done = [], [], threading.Event()
    rt = SimpleNamespace(say=lambda m, **k: (said.append(m), done.set()))
    ctx = SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory,
                       router=SimpleNamespace(chains={"chat": [1]}))
    ctx.app = SimpleNamespace(runtime=rt, registry=SimpleNamespace(embedder=object()))
    channels.use(SimpleNamespace(send_file=lambda p, c: files.append(p) or "Telegram"))
    try:
        SelfTest(ctx).run()
        assert done.wait(5)
    finally:
        channels.use(None)
    assert files and "file I sent on Telegram" in said[0]
