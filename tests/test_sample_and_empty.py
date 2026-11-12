"""'Design one coloring let me see' gets a picture, and Tony never replies with nothing."""
import io

import pytest
from PIL import Image, ImageDraw

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.agent import Agent
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry
from jarvis.skills.base import take_reports


def line_page(subject="x", seed=0, cfg=None, style="line"):
    im = Image.new("RGB", (768, 1024), "white")
    d = ImageDraw.Draw(im)
    d.ellipse([200, 300, 600, 700], fill=(240, 140, 30) if style == "colour" else None, outline="black", width=12)
    if style == "colour":
        d.rectangle([0, 800, 768, 1024], fill=(50, 160, 60), outline="black", width=8)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


class Chan:
    def __init__(self):
        self.sent = []

    def confirm(self, d):
        return True

    def ask(self, q, o):
        return None

    def send_file(self, path, caption=""):
        self.sent.append((path, caption))
        return "Telegram"


def agent(memory, embedder, replies, tmp_path=None):
    llm = ScriptedLLM(replies)
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 3)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    return Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False), llm, reg


def test_the_users_words_reach_the_sample_tool(memory, embedder):
    _, _, reg = agent(memory, embedder, [])
    names = [s.name for s in reg.select("Design one coloring let me see", 6)]
    assert "make_coloring_page" in names and "make_coloring_book" in names


def test_sample_page_is_drawn_and_sent(memory, tmp_path, monkeypatch):
    from jarvis import coloring_book as cb
    from jarvis.skills.coloring import MakeColoringPage
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(cb, "draw", line_page)
    ch = Chan()
    channels.use(ch)
    try:
        out = MakeColoringPage(SkillContext(config={}, memory=memory, router=None)).run(subject="a happy lion cub in a jungle")
        cbn = MakeColoringPage(SkillContext(config={}, memory=memory, router=None)).run(kind="color_by_number")
    finally:
        channels.use(None)
    text = take_reports(out)[1][0]
    assert text.startswith("🎨 Here's a sample coloring page: a happy lion cub in a jungle. I've sent it to you on Telegram.")
    assert ch.sent[0][1].startswith("Sample page:") and ch.sent[0][0].endswith(".png")
    assert len(ch.sent) == 3 and ch.sent[2][1].startswith("Answer key")          # colour-by-number: page + answer
    assert "colour-by-number page" in take_reports(cbn)[1][0]


def test_bad_pictures_get_retried_then_explained(tmp_path):
    from jarvis import coloring_book as cb
    tries = []

    def grey(subject, seed, cfg, style="line"):
        tries.append(seed)
        im = Image.new("RGB", (768, 1024), (128, 128, 128))
        b = io.BytesIO()
        im.save(b, "PNG")
        return b.getvalue()
    with pytest.raises(cb.BookError, match="after 3 tries"):
        cb.make_sample("a lion", {}, tmp_path, draw_fn=grey)
    assert len(tries) == 3


def test_empty_reply_gets_a_second_chance(memory, embedder):
    a, llm, _ = agent(memory, embedder, ["", "Here is your answer."])
    assert a.run("Design one coloring let me see") == "Here is your answer."
    assert "your reply was EMPTY" in llm.calls[1]["messages"][-1]["content"]


def test_never_an_empty_reply(memory, embedder):
    a, _, _ = agent(memory, embedder, ["", ""])
    out = a.run("hello there")
    assert out.strip() and "say it again" in out


def test_empty_after_a_tool_passes_on_the_result(memory, embedder):
    a, _, reg = agent(memory, embedder, [call("calculator", '{"expression": "6*7"}'), ""])
    assert a.run("what is 6 times 7") == "Here's what I got:\n6*7 = 42"


def test_book_status_answers(memory):
    import json
    import time

    from jarvis.skills.coloring import JOB_KEY, book_status
    assert "not making a coloring book" in book_status(memory)
    memory.kv_set(JOB_KEY, json.dumps({"theme": "safari", "status": "running", "step": "making page 7 of 25",
                                       "started": time.time() - 360}))
    assert book_status(memory).startswith("Yes: I'm making your book about “safari” right now (making page 7 of 25), started 6")
    memory.kv_set(JOB_KEY, json.dumps({"theme": "safari", "status": "done", "title": "Safari Fun", "pages_done": 25,
                                       "where": "C:/Docs/Tony Books/safari", "started": time.time()}))
    assert book_status(memory).startswith("It's ready: “Safari Fun”, 25 pages.")
    memory.kv_set(JOB_KEY, json.dumps({"theme": "safari", "status": "failed", "step": "no picture service answered",
                                       "started": time.time()}))
    assert "stopped: no picture service answered" in book_status(memory)


def test_are_you_designing_gets_the_status_directly(memory, embedder):
    a, llm, _ = agent(memory, embedder, [])
    assert a.run("Are you designing the color book").startswith("I'm not making a coloring book right now")
    assert llm.calls == []                                                   # answered without the model


def test_try_again_later_is_not_accepted(memory, embedder):
    a, llm, _ = agent(memory, embedder, [
        "I'm having trouble with the picture. I'm going to try one more time, please bear with me.",
        "That picture didn't come out clean: the service kept adding grey. Want a different animal?"])
    out = a.run("design one coloring page")
    assert out.startswith("That picture didn't come out clean") and "Don't promise a later attempt" in \
        llm.calls[1]["messages"][-1]["content"]
