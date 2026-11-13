"""'Send me a screenshot of my extended screen': screen 2, called by its name, and a clear answer if it isn't there."""
import types

import pytest

from jarvis.skills import vision
from jarvis.skills.base import SkillError


class FakeMss:
    def __init__(self, screens):
        self.monitors = [{"left": 0, "top": 0, "width": 3840, "height": 1080}] + [
            {"left": 1920 * i, "top": 0, "width": 1920, "height": 1080} for i in range(screens)]
        self.grabbed = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def grab(self, mon):
        self.grabbed.append(mon)
        return types.SimpleNamespace(rgb=b"\0" * 12, size=(2, 2))


@pytest.fixture
def screens(monkeypatch):
    monkeypatch.setitem(vision._SCREENS, "count", 1)        # put back afterwards: other tests fake the capture

    def use(n):
        fake = FakeMss(n)
        mod = types.SimpleNamespace(mss=lambda: fake, tools=types.SimpleNamespace(to_png=lambda rgb, size: b"PNG"))
        monkeypatch.setitem(__import__("sys").modules, "mss", mod)
        monkeypatch.setitem(__import__("sys").modules, "mss.tools", mod.tools)
        return fake
    return use


def test_the_extended_screen_is_screen_2_and_called_that(screens):
    fake = screens(2)
    png, what = vision.grab("", 2)
    assert png == b"PNG" and fake.grabbed[-1]["left"] == 1920 and what == "your second (extended) screen"
    assert vision.grab("", 1)[1] == "your main screen" and vision.grab("", 0)[1] == "all your screens together"


def test_one_screen_is_still_the_whole_screen(screens):
    screens(1)
    assert vision.grab("", 1)[1] == "your whole screen"


def test_missing_second_screen_says_why(screens):
    screens(1)
    with pytest.raises(SkillError, match="Windows sees 1 screen.*Extend"):
        vision.grab("", 2)


def test_each_screen_is_sent_as_its_own_picture(screens, tmp_path):
    from jarvis import channels
    from jarvis.skills import SkillContext
    from jarvis.skills.sharing import SendScreenshot
    fake = screens(3)
    sent = []
    ch = type("C", (), {"send_file": lambda self, p, c="": sent.append(c) or "Telegram", "confirm": lambda s, d: True,
                        "ask": lambda s, q, o: None})()
    channels.use(ch)
    try:
        out = SendScreenshot(SkillContext(config={"python": {"workdir": str(tmp_path)}})).run(each_screen=True)
    finally:
        channels.use(None)
    assert out.startswith("3 screen(s)") and len(sent) == 3 and len(fake.grabbed) == 3
    assert sent[0].startswith("Your main screen") and sent[1].startswith("Your second (extended) screen")
    assert sent[2].startswith("Screen 3")


def _send(tmp_path, **kw):
    from jarvis import channels
    from jarvis.skills import SkillContext
    from jarvis.skills.sharing import SendScreenshot
    sent = []
    ch = type("C", (), {"send_file": lambda self, p, c="": sent.append(c) or "Telegram", "confirm": lambda s, d: True,
                        "ask": lambda s, q, o: None})()
    channels.use(ch)
    try:
        out = SendScreenshot(SkillContext(config={"python": {"workdir": str(tmp_path)}})).run(**kw)
    finally:
        channels.use(None)
    return out, sent


def test_a_plain_screenshot_with_two_screens_sends_both(screens, tmp_path):
    screens(2)
    out, sent = _send(tmp_path)
    assert len(sent) == 2 and sent[0].startswith("Your main screen") and sent[1].startswith("Your second (extended)")


def test_naming_one_screen_sends_only_that_one(screens, tmp_path):
    screens(2)
    out, sent = _send(tmp_path, monitor=1)
    assert len(sent) == 1 and sent[0].startswith("Your main screen")
    out, sent = _send(tmp_path, monitor=2)
    assert len(sent) == 1 and sent[0].startswith("Your second (extended)")


def test_one_screen_still_one_picture(screens, tmp_path):
    screens(1)
    out, sent = _send(tmp_path)
    assert len(sent) == 1 and sent[0].startswith("Your whole screen") and out.startswith("Sent a screenshot")


def test_looking_with_no_screen_named_sees_both(screens):
    fake = screens(2)
    png, what = vision.grab("", None)
    assert what == "all your screens together" and fake.grabbed[-1]["width"] == 3840
