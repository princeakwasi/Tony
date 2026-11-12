"""Pages in the user's chosen style (a cute character in a full-page scene, clean even outlines, no grey), with an
optional example picture Gemini copies the style of; photos sent on Telegram can be that example."""
import io
import json

import pytest
from PIL import Image, ImageDraw

from jarvis import coloring_book as cb


def png(img):
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def clean_scene():
    im = Image.new("L", (1088, 1456), 255)
    d = ImageDraw.Draw(im)
    d.ellipse([350, 400, 750, 800], outline=0, width=8)                 # the character
    for x in (100, 900):
        d.line([(x, 1456), (x + 60, 300)], fill=0, width=8)            # trees
        d.ellipse([x - 120, 150, x + 200, 380], outline=0, width=8)
    d.line([(0, 1100), (1088, 1050)], fill=0, width=8)                  # ground
    return png(im)


def shaded():
    im = Image.new("L", (1088, 1456), 255)
    d = ImageDraw.Draw(im)
    for y in range(0, 1456, 4):
        d.line([(0, y), (1088, y)], fill=80 + (y % 120))                # grey everywhere
    return png(im)


def test_clean_scene_passes_shading_is_rejected():
    page, ink = cb.to_line_art(clean_scene())
    assert page.size == (2550, 3300) and ink < 0.30
    with pytest.raises(cb.BookError, match="grey shading"):
        cb.to_line_art(shaded())


def test_prompt_describes_the_house_style():
    p = cb.LINE_ART.format(subject="a happy lion cub in a jungle", detail=cb.detail_for("4-8"))
    for must in ("kawaii", "large shiny eyes", "fills the whole portrait page", "every shape closed", "no grey",
                 "no text", "trees, big leaves"):
        assert must in p, must
    assert "Only a few big background elements" in cb.LINE_ART.format(subject="x", detail=cb.detail_for("2-4"))
    assert "detailed background" in cb.LINE_ART.format(subject="x", detail=cb.detail_for("8-12"))


def test_gemini_gets_the_example_and_a_3_by_4_page(monkeypatch):
    from jarvis import video_maker as vm
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    sent = {}

    class R:
        status_code = 200

        def json(self):
            import base64
            return {"candidates": [{"content": {"parts": [{"inlineData": {"data": base64.b64encode(b"img").decode()}}]}}]}

    class Http:
        def post(self, url, params=None, timeout=None, json=None):
            sent.update(json)
            return R()
    assert vm.image_gemini("draw a lion", 768, 1024, "m", http=Http(), ref=b"\x89PNG example") == b"img"
    parts = sent["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/png" and "style example" in parts[1]["text"]
    assert sent["generationConfig"]["imageConfig"]["aspectRatio"] == "3:4"


def test_draw_passes_the_style_and_detail(monkeypatch):
    from jarvis import video_maker as vm
    seen = {}
    monkeypatch.setattr(vm, "picture_order", lambda cfg: ["gemini"])
    monkeypatch.setattr(vm, "image_gemini", lambda prompt, w, h, model, http=None, ref=None:
                        seen.update(prompt=prompt, ref=ref, w=w, h=h) or b"x")
    cb.draw("a lion cub in a jungle", 1, {"_style_ref": b"EX", "_detail": cb.DETAIL["older"]})
    assert seen["ref"] == b"EX" and "detailed background" in seen["prompt"] and (seen["w"], seen["h"]) == (768, 1024)


def test_style_example_is_remembered(memory, tmp_path):
    from jarvis.skills import SkillContext
    from jarvis.skills.coloring import MakeColoringBook
    ex = tmp_path / "lion.jpg"
    ex.write_bytes(b"jpg")
    s = MakeColoringBook(SkillContext(config={}, memory=memory, router=None))
    assert s._style(str(ex)) == str(ex)
    assert s._style() == str(ex)                                        # next book: same style without asking


def test_photo_on_telegram_is_saved_and_handed_to_tony(tmp_path, monkeypatch):
    from jarvis.integrations import telegram as tg
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    bot = tg.TelegramBot.__new__(tg.TelegramBot)
    bot.api = type("API", (), {"download": lambda self, fid: b"\xff\xd8 jpeg bytes"})()
    turns = []
    bot._agent_turn = lambda chat, text: turns.append(text)
    bot._photo_in(5, "file1", "make my coloring books like this")
    saved = list((tmp_path / "Pictures" / "Tony Telegram").glob("photo-*.jpg"))
    assert len(saved) == 1 and saved[0].read_bytes() == b"\xff\xd8 jpeg bytes"
    assert turns == [f"[The user sent a photo, saved at {saved[0]}] make my coloring books like this"]


def test_plan_asks_for_a_character_in_a_scene():
    assert "ONE cute main character doing something, in its own scene" in cb.PLAN
