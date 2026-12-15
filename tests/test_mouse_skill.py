"""Tony seeing the user's mouse (jarvis/skills/mouse_skill.py): where it is and what's under it, only when asked."""
import io
import re
import sys
import types

import pytest
from PIL import Image

from jarvis.integrations import screen_windows as sw
from jarvis.skills import mouse_skill
from jarvis.skills.base import SkillContext, SkillError
from jarvis.skills.mouse_skill import TRIGGERS, MousePosition, WhatAmIPointingAt, crop_around

POINT = {"x": 812, "y": 430, "window": {"title": "Inbox - Gmail - Google Chrome", "class": "Chrome_WidgetWin_1", "exe": "chrome.exe"}}


def ctx(router=None):
    return SkillContext(config={}, memory=None, router=router)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(sw, "pointer", lambda: dict(POINT))


def test_he_says_where_the_mouse_is_and_what_it_is_over(windows):
    out = MousePosition(ctx()).run()
    assert "x=812, y=430" in out and "chrome" in out and "Inbox - Gmail" in out


def test_off_windows_he_says_so_plainly(monkeypatch):
    monkeypatch.setattr(sw, "supported", lambda: False)
    with pytest.raises(SkillError, match="only on Windows"):
        MousePosition(ctx()).run()
    assert sw.pointer() is None


def test_a_pointer_windows_wont_give_is_said(monkeypatch):
    monkeypatch.setattr(sw, "supported", lambda: True)
    monkeypatch.setattr(sw, "pointer", lambda: None)
    with pytest.raises(SkillError, match="wouldn't tell me"):
        MousePosition(ctx()).run()


def test_what_am_i_pointing_at_sends_a_marked_crop_to_the_vision_model(windows, monkeypatch):
    seen = {}
    monkeypatch.setattr(mouse_skill, "crop_around", lambda x, y: seen.setdefault("at", (x, y)) and b"png")
    monkeypatch.setattr(mouse_skill, "ask_vision", lambda router, q, png: seen.update(q=q, png=png) or "The Send button.")
    router = types.SimpleNamespace(chains={"vision": [object()]})
    out = WhatAmIPointingAt(ctx(router)).run()
    assert seen["at"] == (812, 430) and seen["png"] == b"png" and "red ring" in out and "The Send button." in out
    assert WhatAmIPointingAt.risky is True and MousePosition.risky is False         # a picture leaves the laptop; a position doesn't


def test_without_a_vision_model_it_says_so(windows):
    with pytest.raises(SkillError, match="no vision model"):
        WhatAmIPointingAt(ctx(types.SimpleNamespace(chains={}))).run()


def _fake_mss(monkeypatch, monitors):
    class Shot:
        def __init__(self, r):
            self.size, self.rgb = (r["width"], r["height"]), bytes(r["width"] * r["height"] * 3)

    class Sct:
        def __init__(self):
            self.monitors = [{"left": 0, "top": 0, "width": 0, "height": 0}] + monitors

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def grab(self, r):
            self.region = r
            Sct.last = r
            return Shot(r)
    mod = types.ModuleType("mss")
    mod.mss = Sct
    monkeypatch.setitem(sys.modules, "mss", mod)
    return Sct


def test_the_crop_is_centred_on_the_pointer_marked_and_kept_on_the_screen(monkeypatch):
    sct = _fake_mss(monkeypatch, [{"left": 0, "top": 0, "width": 1920, "height": 1080}])
    img = Image.open(io.BytesIO(crop_around(960, 540)))
    assert img.size == (640, 420) and sct.last["left"] == 640 and sct.last["top"] == 330
    assert img.getpixel((320, 210 - 14)) == (255, 0, 0)                              # the ring is drawn around the pointer
    crop_around(5, 3)                                                                # a corner: shifted in, not off the screen
    assert sct.last["left"] == 0 and sct.last["top"] == 0


def test_on_a_second_screen_it_crops_that_screen(monkeypatch):
    sct = _fake_mss(monkeypatch, [{"left": 0, "top": 0, "width": 1920, "height": 1080},
                                  {"left": 1920, "top": 0, "width": 1280, "height": 720}])
    crop_around(3000, 100)
    assert sct.last["left"] >= 1920 and sct.last["left"] + 640 <= 3200


@pytest.mark.parametrize("said", ["where's my mouse", "where is my cursor?", "can you see my mouse", "what am I pointing at",
                                  "what is under my mouse", "what's my cursor on", "what is this button", "click on this"])
def test_the_ways_of_asking(said):
    assert re.search(TRIGGERS, said, re.I)


@pytest.mark.parametrize("said", ["what's the weather", "move the mouse to the corner", "buy a mouse trap", "open notepad", "track my mouse all day"])
def test_other_requests_dont_pick_it(said):
    assert not re.search(TRIGGERS, said, re.I)
