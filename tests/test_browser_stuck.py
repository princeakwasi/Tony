"""'couldn't start the browser: BrowserType.connect_over_cdp: Timeout 30000ms exceeded' — Tony's Chrome window was up
(its remote-control port answered) but wouldn't let him connect. He retried the same thing, told the user to close
the windows, and fix_problems found "nothing that needs fixing" (it only checked whether the port was down). Now he
waits longer, restarts his OWN window himself (only the one running his profile), and fix_problems can do it too."""
from types import SimpleNamespace

import pytest

from jarvis.integrations import browser as br
from jarvis.integrations.browser import Browser, BrowserError
from jarvis.skills import SkillContext

TIMEOUT = "BrowserType.connect_over_cdp: Timeout 30000ms exceeded."


class Stuck(Browser):
    """The real _call/reset/restart machinery; connections 0..`bad`-1 fail to connect, later ones work."""

    def __init__(self, tmp_path, bad):
        super().__init__(tmp_path / "chrome-profile", mode="edge", app="chrome")
        self._sleep = lambda s: None
        self.bad, self.gens, self.connect_ms = bad, [], []

    def _loop(self, q, ready, gen):
        self.gens.append(gen)
        self.connect_ms.append(self._connect_ms)
        if gen < self.bad:
            if gen == self._gen:
                self._err = RuntimeError(TIMEOUT)
            ready.set()
            return
        ready.set()
        while True:
            item = q.get()
            if item is None:
                break
            fn, box = item[:2]
            box["result"] = fn(f"page-{gen}")
            box["done"].set()


@pytest.fixture
def machine(monkeypatch):
    """Processes on the computer: Tony's own Chrome (his profile) and the user's own Chrome."""
    seen = {"stopped": [], "told": []}
    monkeypatch.setattr(br, "own_browser_processes", lambda prof: ["tonys-chrome-main", "tonys-chrome-renderer"])
    monkeypatch.setattr(br, "stop_processes", lambda procs, grace=8.0: seen["stopped"].append(list(procs)) or len(procs))
    monkeypatch.setattr(br, "stop_stray_drivers", lambda: 0)
    monkeypatch.setattr(br, "debug_port_up", lambda port: False)
    monkeypatch.setattr(br, "announce", seen["told"].append)
    return seen


def test_a_window_that_wont_let_him_connect_is_restarted_by_himself(tmp_path, machine):
    b = Stuck(tmp_path, bad=4)                    # the first try and all three retries time out
    assert b._call(lambda page: page) == f"page-{b.gens[-1]}" and len(b.gens) == 5
    assert machine["stopped"] == [["tonys-chrome-main", "tonys-chrome-renderer"]]
    assert b.connect_ms[0] == br.CONNECT_MS and b.connect_ms[1] == br.SLOW_CONNECT_MS     # waited longer first
    assert machine["told"] == ["Sir, my Chrome window had stopped answering, so I restarted my Chrome window. It's "
                               "working again."]
    assert b.stuck == "" and b._connect_ms == br.CONNECT_MS


def test_when_even_that_fails_he_says_its_his_to_fix_not_the_users(tmp_path, machine):
    b = Stuck(tmp_path, bad=99)
    with pytest.raises(BrowserError) as e:
        b._call(lambda page: page)
    msg = str(e.value)
    assert "close every" not in msg and "I already restarted my Chrome window" in msg and "fix_problems" in msg
    assert "Timeout 30000ms" in b.stuck
    with pytest.raises(BrowserError, match="a few minutes ago, so I haven't done it again yet"):
        b._call(lambda page: page)
    assert len(machine["stopped"]) == 1                    # at most once per 10 minutes by himself


@pytest.mark.parametrize("prof,ok", [
    (r"C:\Users\Prince\.jarvis\chrome-profile", True),
    ("/home/p/.jarvis/edge-profile", True),
    (r"C:\Users\Prince\AppData\Local\Google\Chrome\User Data", False),
    (r"C:\Users\Prince\AppData\Local\Microsoft\Edge\User Data", False),
    ("/home/p/.config/google-chrome", False),
])
def test_only_tonys_own_profile_folder_is_ever_restarted(prof, ok):
    assert br.own_profile(prof) is ok


def test_only_processes_running_tonys_profile_are_picked(monkeypatch, tmp_path):
    import psutil
    mine = str(tmp_path / ".jarvis" / "chrome-profile")
    procs = [SimpleNamespace(pid=1, info={"pid": 1, "cmdline": ["chrome.exe", f"--user-data-dir={mine}",
                                                                 "--remote-debugging-port=9223"]}),
             SimpleNamespace(pid=2, info={"pid": 2, "cmdline": ["chrome.exe", "--type=renderer",
                                                                 f'--user-data-dir="{mine}"']}),
             SimpleNamespace(pid=3, info={"pid": 3, "cmdline": ["chrome.exe"]}),                  # the user's own
             SimpleNamespace(pid=4, info={"pid": 4, "cmdline": ["chrome.exe", "--user-data-dir=C:/other"]})]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter(procs))
    assert [p.pid for p in br.own_browser_processes(mine)] == [1, 2]
    assert br.own_browser_processes(r"C:\Users\P\AppData\Local\Google\Chrome\User Data") == []


def test_fix_problems_finds_a_window_that_is_open_but_stuck(monkeypatch, tmp_path):
    from jarvis import repair
    monkeypatch.setattr(br, "debug_port_up", lambda port: True)
    app = SimpleNamespace(cfg={"browser": {"mode": "edge", "app": "chrome"}})
    ctx = SkillContext(config=app.cfg, memory=None, router=None)
    assert repair._browser(app, ctx) == []                       # open and working: nothing to do
    calls = []

    class B:
        stuck = TIMEOUT

        def restart_window(self, force=False):
            calls.append(("restart", force))
            return "restarted my Chrome window, which had stopped answering"

        def on_page(self, fn):
            calls.append(("page", fn(SimpleNamespace(url="https://www.blogger.com/"))))

    ctx._browser = B()
    (p,) = repair._browser(app, ctx)
    assert p.id == "browser.stuck" and p.safe and "won't let me connect" in p.what and p.still()
    assert p.apply().endswith("it answers again") and not p.still()
    assert calls == [("restart", True), ("page", "https://www.blogger.com/")]
