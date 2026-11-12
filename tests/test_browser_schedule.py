"""Reading schedules/calendars right: wait for the page, keep day->shift pairs, flag sign-in pages, look visually."""
import io

from jarvis.integrations import browser as br
from jarvis.skills.browser_skills import BrowserLook, show
from jarvis.skills.base import SkillContext, SkillError


class SlowPage:
    """Shows 'Loading…' for the first few reads, then the schedule."""
    url, reads, waits = "https://work.example/rota", 0, 0

    def wait_for_load_state(self, *a, **k):
        pass

    def inner_text(self, sel):
        self.reads += 1
        return "Loading…" if self.reads < 4 else "Rota\nTue 17 Nov 07:00-15:00"

    def evaluate(self, js):
        return js is br.BUSY_JS and self.reads < 4

    def wait_for_timeout(self, ms):
        self.waits += ms


def test_settle_waits_out_loading_placeholder():
    p = SlowPage()
    br.settle(p)
    assert p.reads >= 6 and "Tue 17 Nov" in p.inner_text("body")


def test_settle_never_raises_and_is_bounded():
    class Broken:
        def wait_for_load_state(self, *a, **k):
            raise TimeoutError

        def inner_text(self, sel):
            raise RuntimeError("gone")
    br.settle(Broken())

    class Changing(SlowPage):
        def inner_text(self, sel):
            self.reads += 1
            return f"tick {self.reads}"
    p = Changing()
    br.settle(p, stable_ms=2000)
    assert p.waits == 2000


def test_structured_text_and_show():
    st = {"tables": ["Columns: Date | Shift\nDate: Tue 17 Nov | Shift: 07:00-15:00"],
          "dated": ["Thu 2026-11-19 => 19 14:00-22:00"], "login": False}
    txt = br.structured_text(st)
    assert "Table 1:" in txt and "Date: Tue 17 Nov | Shift: 07:00-15:00" in txt and "Thu 2026-11-19 => 19" in txt
    out = show({"title": "Rota", "url": "u", "text": "flat", "structured": txt})
    assert "STRUCTURED" in out and "Never fill in or guess" in out and out.index("STRUCTURED") < out.index("PAGE TEXT")
    assert "STRUCTURED" not in show({"title": "x", "url": "u", "text": "t"})


def test_sign_in_pages_are_flagged_by_mode():
    r = {"title": "Sign in", "url": "u", "text": "Password", "login": True}
    assert "open_edge_window" in show(r) and "can't sign in here" in show(r)
    assert "Tony Edge window" in show(r, mode="edge") and "jarvis edge" not in show(r, mode="edge")


def _png(h):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1000, h), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_snapshots_split_a_long_page():
    class P(SlowPage):
        def screenshot(self, full_page=False, path=None):
            assert full_page
            return _png(2500)
    parts = br.op_snapshots(P())
    assert len(parts) == 3


def test_browser_look_reads_each_part_with_strict_prompt(monkeypatch):
    asked = []

    class Router:
        chains = {"vision": ["v"]}

    import jarvis.llm.vision as vision
    monkeypatch.setattr(vision, "ask_vision", lambda router, q, img: asked.append(q) or "Tue 17 Nov 07:00-15:00")

    class B:
        def snapshots(self):
            return [b"a", b"b"]
    ctx = SkillContext(config={}, memory=None, router=Router())
    ctx._browser = B()
    out = BrowserLook(ctx).run("which days do I work?")
    assert out.count("Tue 17 Nov") == 2 and "Part 2 of 2" in out
    assert all("exactly as shown" in q and "instead of guessing" in q and "which days do I work?" in q for q in asked)


def test_browser_look_without_vision_model():
    class Router:
        chains = {}
    import pytest
    with pytest.raises(SkillError):
        BrowserLook(SkillContext(config={}, memory=None, router=Router())).run("days?")
