"""Photos sent on Telegram: robust download, nothing forgotten when it fails, and "the picture I sent" never means
a screenshot of the computer."""
import io
from pathlib import Path

import httpx
import pytest

from conftest import ScriptedLLM
from jarvis.integrations import telegram as tg
from jarvis.integrations.telegram import TelegramAPI, photo_ids
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import SkillError
from jarvis.skills.vision import LookAtSentPhoto
from jarvis.llm.router import Router
from test_telegram import ME, drain, make  # noqa: F401  (make is a fixture)


def png_bytes():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(b, "PNG")
    return b.getvalue()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def photo_msg(caption="", uid=5):
    m = {"message_id": uid, "chat": {"id": ME, "type": "private"}, "from": {"id": ME},
         "photo": [{"file_id": "small", "file_size": 20_000}, {"file_id": "mid", "file_size": 400_000},
                   {"file_id": "huge", "file_size": 6_000_000}]}
    if caption:
        m["caption"] = caption
    return {"update_id": uid, "message": m}


def test_photo_ids_prefers_a_reasonable_size_then_smaller_then_huge():
    sizes = photo_msg()["message"]["photo"]
    assert photo_ids(sizes) == ["mid", "small", "huge"]


def test_download_retries_after_a_timeout(monkeypatch):
    monkeypatch.setattr(tg.time, "sleep", lambda s: None)
    n = {"get": 0}

    def handler(req):
        if "getFile" in str(req.url):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "photos/x.jpg"}})
        n["get"] += 1
        if n["get"] < 3:
            raise httpx.ReadTimeout("The read operation timed out")
        return httpx.Response(200, content=b"JPEGDATA")

    api = TelegramAPI("123:abc", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert api.download("f") == b"JPEGDATA" and n["get"] == 3


def test_download_gives_up_with_a_clear_error(monkeypatch):
    monkeypatch.setattr(tg.time, "sleep", lambda s: None)

    def handler(req):
        if "getFile" in str(req.url):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "p.jpg"}})
        raise httpx.ReadTimeout("The read operation timed out")

    api = TelegramAPI("123:abc", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(RuntimeError, match="ReadTimeout"):
        api.download("f", attempts=2)


def test_photo_is_saved_remembered_and_handled_with_its_caption(make, home):
    bot, api, llm = make(["Nice picture, Sir."])
    api.download = lambda fid: png_bytes()
    bot.handle_update(photo_msg("I like something like this and more clear"))
    drain(bot)
    saved = list((home / "Pictures" / "Tony Telegram").glob("photo-*.png"))
    assert len(saved) == 1
    assert tg.last_photo(bot.app.memory)["path"] == str(saved[0])
    first = llm.calls[0]["messages"][-1]["content"]
    assert str(saved[0]) in first and "I like something like this and more clear" in first
    assert "Nice picture, Sir." in api.texts()


def test_smaller_copy_used_when_the_first_wont_download(make, home):
    bot, api, llm = make(["ok"])
    tried = []

    def dl(fid):
        tried.append(fid)
        if fid == "mid":
            raise RuntimeError("ReadTimeout: timed out")
        return png_bytes()
    api.download = dl
    bot.handle_update(photo_msg("hi"))
    drain(bot)
    assert tried == ["mid", "small"] and list((home / "Pictures" / "Tony Telegram").glob("*.png"))


def test_failed_photo_is_not_forgotten_and_retried(make, home, monkeypatch):
    bot, api, llm = make(["Got it now: a lion."])
    timers = []

    class FakeTimer:
        def __init__(self, secs, fn):
            self.secs, self.fn, self.daemon = secs, fn, False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass
    monkeypatch.setattr(tg.threading, "Timer", FakeTimer)
    api.download = lambda fid: (_ for _ in ()).throw(RuntimeError("ReadTimeout: The read operation timed out"))
    bot.handle_update(photo_msg("make it like this"))
    drain(bot)
    said = api.texts()[-1]
    assert "didn't come through" in said and "try again" in said and "make it like this" in said
    assert tg.pending_photo(bot.app.memory)["ids"] == ["mid", "small", "huge"]
    assert said in bot.app.agent._inbox or any(said in m for m in bot.app.agent._inbox)   # he knows about it
    assert [t.secs for t in timers if t.secs == 15] == [15]
    retry = next(t for t in timers if t.secs == 15)
    # the retry succeeds: the photo is handled with the original caption, and nothing is pending any more
    api.download = lambda fid: png_bytes()
    retry.fn()
    drain(bot)
    assert not tg.pending_photo(bot.app.memory).get("ids")
    assert "make it like this" in llm.calls[0]["messages"][-1]["content"]
    assert "Got it now: a lion." in api.texts()


def test_last_retry_failure_asks_to_send_again(make, monkeypatch):
    bot, api, llm = make([])
    api.download = lambda fid: (_ for _ in ()).throw(RuntimeError("timed out"))
    bot._photo_in(ME, ["a"], "", retry=len(bot.PHOTO_RETRIES))
    assert "send it again" in api.texts()[-1] and "try again in" not in api.texts()[-1]


# ---- "can you see the picture I sent?" ---------------------------------------------------------------------------

@pytest.mark.parametrize("q", ["Can u see the picture I sent to you", "did you get my photo?",
                               "what do you think of the image I just sent", "[The user sent a photo on Telegram, "
                               "saved at C:/x.jpg] like this"])
def test_sent_photo_requests_offer_the_photo_tool_never_the_screenshot(memory, embedder, tmp_path, q):
    ctx = SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory, router=None)
    reg = SkillRegistry.discover(ctx, embedder)
    names = [s.name for s in reg.select(q, 12, sticky=["look_at_screen"])]
    assert "look_at_sent_photo" in names and "look_at_screen" not in names


def test_screen_questions_still_get_the_screen_tool(memory, embedder, tmp_path):
    ctx = SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory, router=None)
    reg = SkillRegistry.discover(ctx, embedder)
    names = [s.name for s in reg.select("what's on my screen right now?", 12)]
    assert "look_at_screen" in names and "look_at_sent_photo" not in names


def vision_ctx(memory, tmp_path, answer="A cute lion cub coloring page."):
    vis = ScriptedLLM([answer])
    return SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory,
                        router=Router({"vision": [vis], "chat": [ScriptedLLM([])]})), vis


def test_look_at_sent_photo_describes_the_saved_photo(memory, tmp_path):
    p = tmp_path / "photo.png"
    p.write_bytes(png_bytes())
    tg.remember_photo(memory, p)
    ctx, vis = vision_ctx(memory, tmp_path)
    out = LookAtSentPhoto(ctx).run()
    assert "A cute lion cub" in out and str(p) in out and vis.calls


def test_look_at_sent_photo_downloads_a_pending_one(memory, tmp_path, monkeypatch):
    class Bot:
        def _fetch_photo(self, ids):
            p = tmp_path / "late.png"
            p.write_bytes(png_bytes())
            return p
    monkeypatch.setattr(tg, "CURRENT", Bot())
    tg.set_pending_photo(memory, ["x"], "")
    ctx, _ = vision_ctx(memory, tmp_path)
    out = LookAtSentPhoto(ctx).run()
    assert "downloaded it now" in out and not tg.pending_photo(memory).get("ids")


def test_look_at_sent_photo_with_nothing_says_so(memory, tmp_path):
    ctx, _ = vision_ctx(memory, tmp_path)
    with pytest.raises(SkillError, match="no photo"):
        LookAtSentPhoto(ctx).run()
