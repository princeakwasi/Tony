"""'Open YouTube and play music' last night must not turn into music playing this morning:
- when Tony restarts Edge for a background job, what Edge restores and starts playing by itself is paused,
  and he never reopens a music/video page by himself;
- a Telegram message that only reaches him hours later (laptop asleep) is asked about, not done blindly;
- a vague 'go ahead' answers what Tony said last, not an old task; nothing reaches back overnight."""
import threading
import time
from types import SimpleNamespace

from jarvis.agent import task as tasks
from jarvis.integrations import browser as br
from jarvis.integrations import telegram as tg


class Tab:
    def __init__(self, url, playing=True):
        self.url, self.playing = url, playing

    def evaluate(self, js):
        was = self.playing
        self.playing = False
        return 1 if was else 0


def test_media_restored_by_edge_is_paused_and_other_tabs_untouched():
    yt, mail = Tab("https://www.youtube.com/watch?v=abc"), Tab("https://mail.google.com/")
    assert br.quiet_media([yt, mail]) == 1 and not yt.playing and mail.playing


def test_music_and_video_pages_are_never_reopened_by_themselves():
    for u in ("https://www.youtube.com/watch?v=x", "https://music.youtube.com/", "https://open.spotify.com/track/1",
              "https://audiomack.com/song/x"):
        assert br.MEDIA_URL.search(u)
    assert not br.MEDIA_URL.search("https://www.blogger.com/blog/stats/week/1")


# ---- Telegram: late messages ------------------------------------------------------------------------------------

def bot(stale=30):
    b = tg.TelegramBot.__new__(tg.TelegramBot)
    b.app = SimpleNamespace(cfg={"telegram": {"stale_minutes": stale}})
    b.pending, b.sent, b.handled = {}, [], []
    b.send = lambda chat, text, buttons=None: b.sent.append((text, buttons))
    b.handle_update = lambda u: b.handled.append(u["message"])
    return b


def press(b, yes):
    for _ in range(100):
        if b.pending:
            break
        time.sleep(0.01)
    p = next(iter(b.pending.values()))
    p.result = yes
    p.event.set()


def test_a_message_from_last_night_is_asked_about_not_done():
    b = bot()
    msg = {"date": time.time() - 9 * 3600, "text": "open YouTube and play music"}
    assert b._stale(1, msg, msg["text"])
    text, buttons = b.sent[0]
    assert "open YouTube and play music" in text and "only received it now" in text and "Yes, do it now" in str(buttons)
    press(b, False)
    for _ in range(100):
        if len(b.sent) > 1:
            break
        time.sleep(0.01)
    assert b.sent[-1][0] == "Okay, I've left it." and b.handled == []


def test_yes_does_it_now():
    b = bot()
    msg = {"date": time.time() - 9 * 3600, "text": "open YouTube and play music"}
    b._stale(1, msg, msg["text"])
    press(b, True)
    for _ in range(100):
        if b.handled:
            break
        time.sleep(0.01)
    assert b.handled and b.handled[0]["_fresh"] and not b._stale(1, b.handled[0], msg["text"])


def test_fresh_messages_questions_and_the_switch():
    b = bot()
    assert not b._stale(1, {"date": time.time() - 60, "text": "play music"}, "play music")
    assert not b._stale(1, {"date": time.time() - 9 * 3600, "text": "what's the weather?"}, "what's the weather?")
    assert not bot(stale=0)._stale(1, {"date": time.time() - 9 * 3600, "text": "play music"}, "play music")


# ---- the active task: no reaching back to last night's request -----------------------------------------------------

def test_vague_go_ahead_answers_what_tony_said_last():
    t = {"asked": "open YouTube and play music", "at": time.time() - 600, "reply": "Playing music on YouTube now."}
    assert tasks.relation("go ahead", t, "", "Good morning! 2 problems need fixing: shall I fix them?") == "new"
    assert tasks.relation("go ahead", t, "", "Playing music on YouTube now.") == "continue"
    assert tasks.relation("go ahead", dict(t, at=time.time() - 3 * 3600), "", "Playing music on YouTube now.") == "new"


def test_overnight_tasks_are_not_resumed(memory):
    tasks.save(memory, {"asked": "open YouTube and play music", "at": time.time() - 9 * 3600})
    assert tasks.load(memory) is None
    tasks.save(memory, {"asked": "open YouTube and play music", "at": time.time() - 3600})
    assert tasks.load(memory)["asked"] == "open YouTube and play music"
