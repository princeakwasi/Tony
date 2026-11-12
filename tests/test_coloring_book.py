"""'Make a coloring book': Tony makes the KDP-ready book himself (line-art pages, interior PDF, cover PDF at the
exact size, listing with the AI disclosure), in the background, and reports back."""
import io
import json
import re
import threading

import pytest
from PIL import Image, ImageDraw

from conftest import ScriptedLLM
from jarvis import coloring_book as cb
from jarvis.llm.router import Router
from jarvis.skills import SkillContext


def line_drawing(subject="x", seed=0, cfg=None, dark=False, blank=False):
    im = Image.new("RGB", (1024, 1325), "white")
    d = ImageDraw.Draw(im)
    if dark:
        d.rectangle([0, 0, 1024, 1325], fill=(40, 40, 40))
    elif not blank:
        d.ellipse([200, 300, 820, 920], outline="black", width=14)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


PLAN = {"title": "Friendly Farm Animals", "subtitle": "Fun and Easy Coloring Pages for Kids Ages 4-8",
        "pages": [f"farm animal {i}" for i in range(1, 13)], "description": "Twelve cute farm animals to color.",
        "keywords": [f"farm coloring {i}" for i in range(7)], "categories": ["Coloring", "Animals"]}


def test_clean_line_art_and_rejects():
    page, ink = cb.to_line_art(line_drawing())
    assert page.mode == "1" and page.size == (2550, 3300) and 0.004 < ink < 0.30
    with pytest.raises(cb.BookError, match="too much black"):
        cb.to_line_art(line_drawing(dark=True))
    with pytest.raises(cb.BookError, match="blank"):
        cb.to_line_art(line_drawing(blank=True))


def test_trademarks_are_refused():
    assert cb.trademark_in("Paw Patrol adventures") == "Paw Patrol"
    assert cb.trademark_in("friendly dinosaurs") is None
    with pytest.raises(cb.BookError, match="trademarked"):
        cb.make_book("Disney princesses", Router({"chat": [ScriptedLLM([])]}), {}, None)


def test_the_whole_book(tmp_path, monkeypatch):
    import jarvis.video_maker as vm
    monkeypatch.setattr(vm, "make_picture", lambda *a, **k: (line_drawing(), "fake"))
    router = Router({"chat": [ScriptedLLM([json.dumps(PLAN)])]})
    steps = []
    info = cb.make_book("farm animals", router, {}, tmp_path / "book", pictures=12, draw_fn=line_drawing,
                        progress=steps.append)
    assert info["pictures"] == 12 and info["pages"] == 28 and info["pages"] % 2 == 0     # 4 front + 12 x (picture + blank)
    interior = (tmp_path / "book" / "interior.pdf").read_bytes()
    assert len(re.findall(rb"/Type /Page\b", interior)) == 28
    assert b"/MediaBox [ 0 0 612.0 792.0 ]" in interior                                  # 8.5 x 11 in
    cover = (tmp_path / "book" / "cover.pdf").read_bytes()
    w, h = map(float, re.search(rb"/MediaBox \[ 0 0 ([\d.]+) ([\d.]+) \]", cover).groups())
    assert abs(w / 72 - (0.125 + 8.5 + 28 * 0.002252 + 8.5 + 0.125)) < 0.01 and abs(h / 72 - 11.25) < 0.01
    listing = (tmp_path / "book" / "listing.txt").read_text()
    assert "answer YES for images" in listing and "Trim size: 8.5 x 11 in" in listing and "No bleed" in listing
    assert "Keywords (7 boxes)" in listing and steps[0] == "planning the pages" and "drawing page 12 of 12" in steps[-2]


def test_minimum_page_count_is_met():
    assert cb.interior("T", [cb.blank_page()] * 10, __import__("pathlib").Path("/tmp/_cb_min.pdf")) == 24


def test_royalty_estimate():
    assert cb.royalty(7.99, 54) == 2.49 and cb.royalty(9.99, 120) == round(0.6 * 9.99 - (1.0 + 0.012 * 120), 2)


def test_too_few_good_pictures_is_reported(tmp_path):
    router = Router({"chat": [ScriptedLLM([json.dumps(PLAN)])]})
    with pytest.raises(cb.BookError, match="only 0 usable pictures"):
        cb.make_book("farm animals", router, {}, tmp_path, pictures=12,
                     draw_fn=lambda s, seed, cfg: line_drawing(dark=True))


def test_skill_runs_in_the_background_and_reports_back(memory, tmp_path, monkeypatch):
    from jarvis.skills import coloring
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    said, done = [], threading.Event()
    app = type("A", (), {"say": lambda self, m, alert=False: (said.append(m), done.set())})()
    monkeypatch.setattr(cb, "make_book", lambda theme, router, cfg, folder, pictures, age, **k: {
        "title": "Friendly Farm Animals", "pictures": 25, "pages": 54, "interior": "i.pdf", "cover": "c.pdf",
        "listing": "l.txt", "folder": str(folder), "skipped": [], "price": 7.99, "royalty": 2.49})
    ctx = SkillContext(config={}, memory=memory, router=object())
    ctx.app = app
    s = coloring.MakeColoringBook(ctx)
    assert s.risky and "about 26 AI pictures" in s.describe_call({"theme": "farm animals"})
    assert "Paw Patrol" in s.precheck({"theme": "Paw Patrol"}) and s.precheck({"theme": "farm animals"}) is None
    out = s.run(theme="farm animals")
    assert out.startswith("Started: your 25-picture coloring book") and done.wait(5)
    assert said[0].startswith("📕 Your coloring book is ready: “Friendly Farm Animals”, 25 pictures, 54 pages.")
    assert "answer Yes for images" in said[0]


def test_requests_reach_the_tool(memory, embedder):
    from jarvis.skills import SkillRegistry
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=None), embedder)
    for q in ("design a children's coloring book and sell it", "make a colouring book about dinosaurs", "kdp book"):
        assert "make_coloring_book" in [s.name for s in reg.select(q, 6)], q
