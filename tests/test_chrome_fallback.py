"""When Edge keeps failing, Tony carries on in Google Chrome (his own Chrome profile and port), remembers that, and
tells the user once that the sites need signing in to again there. "use Edge" switches back."""
import pytest
import yaml

import jarvis.integrations.browser as br
from jarvis.skills import SkillContext

REAL_FIND_EDGE, REAL_CHROME_PATH = br.find_edge, br.chrome_path     # (conftest swaps these for "not installed")


class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url

    def is_closed(self):
        return False

    def wait_for_timeout(self, ms):
        pass

    def title(self):
        return ""


class FakeCtx:
    def __init__(self):
        self.pages = [FakePage("https://www.google.com/")]

    def new_page(self):
        p = FakePage()
        self.pages.append(p)
        return p


class FakeCDP:
    def __init__(self):
        self.contexts = [FakeCtx()]

    def is_connected(self):
        return True


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A fake Playwright whose Edge/Chrome connections behave as each test says, and a record of launches."""
    import playwright.sync_api as sync_api
    st = {"connects": [], "launched": [], "edge": lambda: FakeCDP(), "stops": 0}

    class FakePW:
        class chromium:
            @staticmethod
            def connect_over_cdp(url):
                st["connects"].append(url)
                if url.endswith(":9222"):
                    return st["edge"]()
                return FakeCDP()

        def stop(self):
            st["stops"] += 1

    class Starter:
        def start(self):
            return FakePW()
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: Starter())
    monkeypatch.setattr(br, "launch_edge", lambda exe, port, prof, url="", name="Edge":
                        st["launched"].append((name, exe, port, prof)))
    monkeypatch.setattr(br, "find_edge", lambda c="": "msedge.exe")
    monkeypatch.setattr(br, "chrome_path", lambda c="": "chrome.exe")
    monkeypatch.setattr(br, "TAB_FILE", tmp_path / "edge_tabs.json")
    ctx = SkillContext(config={"browser": {"mode": "edge", "edge_profile_dir": str(tmp_path / "edge"),
                                           "chrome_profile_dir": str(tmp_path / "chrome")}}, memory=None, router=None)
    made = []

    def browser():
        b = br.get_browser(ctx)
        b._sleep = lambda s: None
        made.append(b)
        return b
    yield st, ctx, browser, tmp_path
    for b in made:
        b.close()


def saved_settings(tmp_path):
    f = tmp_path / "personal-config.yaml"          # conftest points the personal settings here
    return yaml.safe_load(f.read_text()) if f.is_file() else {}


def test_no_edge_on_this_computer_means_chrome_straight_away(world, monkeypatch):
    st, ctx, browser, tmp = world
    monkeypatch.setattr(br, "find_edge", lambda c="": None)
    b = browser()
    assert b._call(lambda p: p.url) == "https://www.google.com/"
    assert st["launched"] == [("Chrome", "chrome.exe", 9223, str(tmp / "chrome"))]     # its own port and profile
    assert st["connects"] == ["http://127.0.0.1:9223"]
    assert b.app == "chrome" and ctx.config["browser"]["app"] == "chrome"
    assert saved_settings(tmp)["browser"]["app"] == "chrome"                            # stays after a restart
    note = br.take_notice()
    assert "Google Chrome" in note and "sign in" in note and "Facebook" in note and "use Edge" in note


def test_edge_failing_twice_running_hands_over_to_chrome(world):
    st, ctx, browser, tmp = world

    def refuse():
        raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")
    st["edge"] = refuse
    b = browser()
    assert b._call(lambda p: p.url) == "https://www.google.com/"      # the step still got done, in Chrome
    assert [n for n, *_ in st["launched"]] == ["Edge", "Edge", "Chrome"]
    assert b.app == "chrome" and b.app_name == "Chrome" and "wouldn't start" in b.switched
    assert "Google Chrome" in br.take_notice()


def test_one_edge_hiccup_does_not_move_tony_to_chrome(world):
    st, ctx, browser, tmp = world
    tries = []

    def once_then_fine():
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")
        return FakeCDP()
    st["edge"] = once_then_fine
    b = browser()
    assert b._call(lambda p: p.url) == "https://www.google.com/"
    assert b.app == "edge" and "Chrome" not in [n for n, *_ in st["launched"]]
    assert br.take_notice() == "" and "app" not in ctx.config["browser"]


def test_no_chrome_either_keeps_saying_what_is_wrong_with_edge(world, monkeypatch):
    st, ctx, browser, tmp = world
    monkeypatch.setattr(br, "chrome_path", lambda c="": None)

    def refuse():
        raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")
    st["edge"] = refuse
    b = browser()
    with pytest.raises(br.BrowserError, match="ECONNREFUSED"):
        b._call(lambda p: p.url)
    assert b.app == "edge" and br.take_notice() == ""


def test_the_switch_can_be_turned_off(world):
    st, ctx, browser, tmp = world
    ctx.config["browser"]["chrome_fallback"] = False

    def refuse():
        raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")
    st["edge"] = refuse
    b = browser()
    with pytest.raises(br.BrowserError):
        b._call(lambda p: p.url)
    assert b.app == "edge" and "Chrome" not in [n for n, *_ in st["launched"]]


def test_a_connection_that_keeps_breaking_moves_the_step_to_chrome(monkeypatch):
    monkeypatch.setattr(br, "chrome_path", lambda c="": "chrome.exe")
    b = br.Browser("/tmp/x", mode="edge", alt={"port": 9223, "profile": "/tmp/c", "exe": ""})
    b._sleep = lambda s: None
    seen = []

    def call_once(fn, timeout):
        seen.append(b.app)
        if b.app == "edge":
            raise br.BrowserError("Target page, context or browser has been closed")
        return "done in chrome"
    b._call_once = call_once
    assert b._call(lambda p: None) == "done in chrome"
    assert seen == ["edge"] * 4 + ["chrome"] and b.port == 9223 and b.profile_dir == "/tmp/c"


def test_a_slow_page_never_moves_tony_off_edge(monkeypatch):
    # a page that hangs isn't Edge's fault: switching would lose every sign-in for nothing
    monkeypatch.setattr(br, "chrome_path", lambda c="": "chrome.exe")
    b = br.Browser("/tmp/x", mode="edge", alt={"port": 9223, "profile": "/tmp/c", "exe": ""})
    b._sleep = lambda s: None

    def call_once(fn, timeout):
        raise br.BrowserError("the browser took too long to answer (the page may be stuck)")
    b._call_once = call_once
    with pytest.raises(br.BrowserError, match="reconnecting didn't fix it"):
        b._call(lambda p: None)
    assert b.app == "edge" and b.port == 9222


def test_the_notice_goes_straight_to_the_user_when_tony_is_running():
    said = []
    br.set_notice(said.append)
    br.announce("switched")
    assert said == ["switched"] and br.take_notice() == ""


def test_edge_and_chrome_keep_separate_profiles_and_ports():
    edge = br.window_settings({"edge_profile_dir": "/p/edge"})
    chrome = br.window_settings({"app": "chrome", "chrome_profile_dir": "/p/chrome"})
    assert (edge["app"], edge["port"], edge["profile"]) == ("edge", 9222, "/p/edge")
    assert (chrome["app"], chrome["port"], chrome["profile"]) == ("chrome", 9223, "/p/chrome")
    assert br.window_settings({"app": "chrome", "debug_port": 9300})["port"] == 9301


def test_finding_edge_never_returns_chrome(monkeypatch, tmp_path):
    chrome = tmp_path / r"Google\Chrome\Application\chrome.exe"     # (one odd file name on Linux: same lookup)
    chrome.write_text("")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    for k in ("ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(k, raising=False)
    assert REAL_FIND_EDGE() != str(chrome)
    assert REAL_CHROME_PATH() == str(chrome)


def test_tab_lists_are_kept_per_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(br, "TAB_FILE", tmp_path / "edge_tabs.json")
    b = br.Browser("/tmp/x", mode="edge")
    assert b._tab_file().name == "edge_tabs.json"
    b.app = "chrome"
    assert b._tab_file().name == "chrome_tabs.json"


# ---- "use Chrome" / "use Edge" -------------------------------------------------------------------------------

def test_use_chrome_opens_tonys_chrome_window_and_says_sign_ins_are_separate(monkeypatch, tmp_path):
    from jarvis.skills.browser_skills import OpenEdgeWindow
    launched = []
    monkeypatch.setattr(br, "chrome_path", lambda c="": "chrome.exe")
    monkeypatch.setattr(br, "launch_edge", lambda exe, port, prof, url="", name="Edge": launched.append((name, port, prof)))
    ctx = SkillContext(config={"browser": {"mode": "edge", "chrome_profile_dir": str(tmp_path / "c")}},
                       memory=None, router=None)
    closed = []
    ctx._browser = type("Old", (), {"close": lambda self: closed.append(1)})()
    out = OpenEdgeWindow(ctx).run(app="chrome")
    assert launched == [("Chrome", 9223, str(tmp_path / "c"))] and closed == [1] and ctx._browser is None
    assert ctx.config["browser"]["app"] == "chrome" and saved_settings(tmp_path)["browser"]["app"] == "chrome"
    assert "Chrome window" in out and "aren't shared" in out


def test_use_edge_switches_back(monkeypatch, tmp_path):
    from jarvis.skills.browser_skills import OpenEdgeWindow
    launched = []
    monkeypatch.setattr(br, "find_edge", lambda c="": "msedge.exe")
    monkeypatch.setattr(br, "launch_edge", lambda exe, port, prof, url="", name="Edge": launched.append((name, port)))
    ctx = SkillContext(config={"browser": {"mode": "edge", "app": "chrome"}}, memory=None, router=None)
    out = OpenEdgeWindow(ctx).run(app="edge")
    assert launched == [("Edge", 9222)] and ctx.config["browser"]["app"] == "edge" and "Edge window" in out


def test_self_repair_reopens_chrome_not_edge_once_tony_moved(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from jarvis import repair
    launched = []
    monkeypatch.setattr(br, "chrome_path", lambda c="": "chrome.exe")
    monkeypatch.setattr(br, "launch_edge", lambda exe, port, prof, url="", name="Edge": launched.append((name, port)))
    monkeypatch.setattr(repair, "_browser_needed", lambda app: "")
    app = SimpleNamespace(cfg={"browser": {"mode": "edge", "app": "chrome"}})
    (p,) = repair._browser(app, SkillContext(config=app.cfg, memory=None, router=None))
    assert "Chrome window is closed" in p.what
    monkeypatch.setattr(br, "debug_port_up", lambda port: port == 9223 and bool(launched))
    assert p.apply() == "opened my Chrome window again (same sign-ins)" and launched == [("Chrome", 9223)]


def test_tonys_instructions_say_chrome_once_he_works_there():
    from jarvis.agent.loop import CHROME_LINE, _chrome_line
    on = SkillContext(config={"browser": {"mode": "edge", "app": "chrome"}}, memory=None, router=None)
    off = SkillContext(config={"browser": {"mode": "edge"}}, memory=None, router=None)
    assert _chrome_line([type("S", (), {"ctx": on})()]) == CHROME_LINE
    assert _chrome_line([type("S", (), {"ctx": off})()]) == ""


# ---- "please sign in once in that Chrome window": no. Tony signs in himself, and tries Edge again at each start ------

def test_the_switch_notice_asks_nothing_of_the_user():
    msg = br.SWITCHED_MSG.format(why="x")
    assert "Nothing is needed from you" in msg and "please sign in" not in msg.lower() and "try Edge again" in msg


def test_on_chrome_because_edge_failed_the_next_start_tries_edge_and_goes_back(world, tmp_path):
    st, ctx, browser, tmp = world
    ctx.config["browser"].update({"app": "chrome", "chrome_auto": True})
    b = browser()
    assert b._call(lambda p: p.url) == "https://www.google.com/"
    assert st["connects"] == ["http://127.0.0.1:9222"] and b.app == "edge"          # Edge, where the sign-ins are
    assert ctx.config["browser"]["app"] == "edge" and ctx.config["browser"]["chrome_auto"] is False
    assert saved_settings(tmp)["browser"]["app"] == "edge"
    assert "gone back to Microsoft Edge" in br.take_notice()


def test_edge_still_failing_at_the_next_start_moves_back_to_chrome_quietly(world):
    st, ctx, browser, tmp = world
    ctx.config["browser"].update({"app": "chrome", "chrome_auto": True})

    def refuse():
        raise RuntimeError("connect ECONNREFUSED 127.0.0.1:9222")
    st["edge"] = refuse
    br.take_notice()
    b = browser()
    assert b._call(lambda p: p.url) == "https://www.google.com/"                    # the step done, in Chrome
    assert b.app == "chrome" and ctx.config["browser"]["app"] == "chrome"
    assert [n for n, *_ in st["launched"]] == ["Edge", "Chrome"]                     # one try at Edge, no more
    assert br.take_notice() == ""                                                   # told already, not again
