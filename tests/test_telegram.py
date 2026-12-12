import json
import threading
import time

import pytest

from conftest import ScriptedLLM, call
from jarvis import channels
from jarvis.app import App
from jarvis.agent import Agent
from jarvis.integrations.telegram import TelegramBot, TelegramChannel, split_message
from jarvis.llm.embed import Embedder
from jarvis.llm.router import Router
from jarvis.memory.personal import personal
from jarvis.proactive import Proactive
from jarvis.runtime import Runtime
from jarvis.skills import SkillContext, SkillRegistry

ME, STRANGER = 111, 999


class FakeAPI:
    def __init__(self):
        self.sent, self.calls, self.updates = [], [], []

    def call(self, method, **p):
        self.calls.append((method, p))
        if method == "sendMessage":
            self.sent.append(p)
            return {"message_id": len(self.sent)}
        if method == "getUpdates":
            ups, self.updates = self.updates, []
            return ups
        if method == "editMessageText" and 0 < int(p.get("message_id") or 0) <= len(self.sent):
            self.sent[p["message_id"] - 1] = {**self.sent[p["message_id"] - 1], "text": p["text"]}   # as the chat shows it
        return True

    def download(self, file_id):
        return b"OggS-fake-audio"

    def texts(self):
        return [m["text"] for m in self.sent]


def msg(text, user=ME, uid=1):
    return {"update_id": uid, "message": {"message_id": uid, "chat": {"id": user, "type": "private"}, "from": {"id": user}, "text": text}}


def press(data, user=ME, msg_id=1):
    return {"update_id": 99, "callback_query": {"id": "cq", "from": {"id": user}, "data": data,
                                                "message": {"message_id": msg_id, "chat": {"id": user}}}}


@pytest.fixture
def make(memory, embedder, tmp_path):
    def build(replies, allowed=(ME,), transcriber=None):
        llm = ScriptedLLM(replies)
        router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 20)]})
        ctx = SkillContext(config={"python": {"workdir": str(tmp_path)}}, memory=memory, router=router,
                           ask=channels.ask)
        reg = SkillRegistry.discover(ctx, embedder)
        agent = Agent(router, reg, memory, channels.confirm, learn=False)
        agent.proactive = Proactive(memory)
        cfg = {"telegram": {"allowed_user_ids": list(allowed)}, "python": {"workdir": str(tmp_path)}}
        app = App(cfg, router, embedder, memory, reg, agent)
        api = FakeAPI()
        bot = TelegramBot(app, api, state_path=str(tmp_path / "tg.json"), transcriber=transcriber)
        return bot, api, llm
    return build


def drain(bot):
    while bot.work_once(timeout=0.05):
        pass


def test_split_message():
    parts = split_message("line\n" * 2000, limit=4000)
    assert all(len(p) <= 4000 for p in parts) and "".join(parts).count("line") == 2000


def test_text_turn_and_unauthorized(make):
    bot, api, llm = make(["Hello from Jarvis"])
    bot.handle_update(msg("hi"))
    drain(bot)
    assert api.texts()[-1] == "Hello from Jarvis"
    assert ("sendChatAction", {"chat_id": ME, "action": "typing"}) in api.calls
    bot.handle_update(msg("hi", user=STRANGER))
    bot.handle_update(msg("hi again", user=STRANGER))
    assert sum("private assistant" in t for t in api.texts()) == 1 and len(llm.calls) == 1


def test_pairing(make, tmp_path):
    bot, api, _ = make(["ok"], allowed=())
    bot.handle_update(msg("/pair 000000x"))
    assert "Wrong pairing code" in api.texts()[-1]
    first = bot.pair_code
    bot.handle_update(msg(f"/pair {first}"))
    assert bot.pair_code != first             # a used code can't link a second account
    used = bot.pair_code
    bot.handle_update(msg(f"/pair {used}"))   # (already paired: goes to the assistant, not the pairing check)
    assert "Paired" in " ".join(api.texts()) and bot.authorized(ME)
    st = json.loads((tmp_path / "tg.json").read_text())
    assert st["paired"] == [ME] and st["pair_code"] == bot.pair_code


def test_confirm_with_buttons(make, tmp_path):
    bot, api, llm = make([call("write_file", json.dumps({"path": str(tmp_path / "x.txt"), "content": "hi"})), "Done."])
    bot.app.cfg["files"] = {"allowed_dirs": [str(tmp_path)]}
    bot.app.registry.get("write_file").ctx.config["files"] = {"allowed_dirs": [str(tmp_path)]}
    bot.handle_update(msg("save hi to x.txt"))
    t = threading.Thread(target=drain, args=(bot,))
    t.start()
    for _ in range(100):  # wait for the confirmation message
        if any("Allow?" in s for s in api.texts()):
            break
        time.sleep(0.02)
    q = [m for m in api.sent if "Allow?" in m["text"]][0]
    data = q["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert data.endswith(":1")
    bot.handle_update(press(data))
    t.join(5)
    assert (tmp_path / "x.txt").read_text() == "hi" and api.texts()[-1] == "Done."
    assert "✅ Allowed" in api.texts()


def test_ask_user_answered_by_text(make):
    bot, api, llm = make([call("ask_user", json.dumps({"question": "Which city?", "options": ["Accra", "Kumasi"]})), "Kumasi it is."])
    bot.handle_update(msg("weather please"))
    t = threading.Thread(target=drain, args=(bot,))
    t.start()
    for _ in range(100):
        if any("Which city?" in s for s in api.texts()):
            break
        time.sleep(0.02)
    bot.handle_update(msg("kumasi", uid=2))  # typed answer, not a new turn
    t.join(5)
    tool_result = [m for m in llm.calls[-1]["messages"] if m["role"] == "tool"][0]["content"]
    assert tool_result == "The user answered: kumasi" and api.texts()[-1] == "Kumasi it is."


def test_voice_note(make):
    bot, api, llm = make(["Added your deadline."], transcriber=lambda audio, name: "my essay is due friday")
    bot.handle_update({"update_id": 5, "message": {"message_id": 5, "chat": {"id": ME, "type": "private"}, "from": {"id": ME},
                                                   "voice": {"file_id": "F1", "duration": 3}}})
    drain(bot)
    assert "🎙 “my essay is due friday”" in api.texts() and llm.calls[0]["messages"][-1]["content"] == "my essay is due friday"


def test_blog_draft_buttons_publish(make, monkeypatch):
    bot, api, _ = make([])
    pid = personal(bot.app.memory).add_blog_draft(topic="t", title="Cedi story", html="<p>Body text</p>", social="Teaser",
                                                   warnings="", originality=99.0)
    bot.blog_draft(pid)
    sent = api.sent[-1]
    assert "Cedi story" in sent["text"] and "Body text" in sent["text"] and "99.0%" in sent["text"]
    pub = sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    from jarvis.skills import blog
    monkeypatch.setattr(blog.BlogPublish, "run", lambda self, draft_id: f"Published: https://b/{draft_id}")
    bot.handle_update(press(pub))
    drain(bot)
    assert "⏳ Publishing…" in api.texts() and api.texts()[-1] == f"Published: https://b/{pid}"


def test_commands_and_reset(make):
    bot, api, _ = make([])
    bot.handle_update(msg("/plan"))
    assert "No plan" in api.texts()[-1]
    bot.handle_update(msg("/reset"))
    assert "Fresh conversation" in api.texts()[-1]


def test_poll_once_advances_offset(make):
    bot, api, _ = make(["a"])
    api.updates = [msg("/help", uid=41)]
    assert bot.poll_once(timeout=0) == 1 and bot.offset == 42


def test_runtime_fans_out_and_records_once(make):
    bot, api, _ = make([])
    seen = []

    class Term:
        def notify(self, text, alert):
            seen.append((text, alert))

        def blog_draft(self, pid):
            pass

    rt = Runtime(bot.app, [Term(), bot])
    rt.say("⏰ Deadline in 1 day: Thesis", alert=True)
    assert seen == [("⏰ Deadline in 1 day: Thesis", True)] and api.texts()[-1] == "⏰ Deadline in 1 day: Thesis"
    assert bot.app.agent._inbox == ["⏰ Deadline in 1 day: Thesis"]


def test_channels_dispatch_per_thread():
    class Yes:
        def confirm(self, d):
            return True

        def ask(self, q, o):
            return "answer"

    channels.use(None)
    assert channels.confirm("x") is False and channels.ask("q", []) is None
    out = {}

    def worker():
        channels.use(Yes())
        out["c"], out["a"] = channels.confirm("x"), channels.ask("q", [])
    t = threading.Thread(target=worker)
    t.start(); t.join()
    assert out == {"c": True, "a": "answer"} and channels.confirm("x") is False  # main thread unaffected


def _await_text(api, needle, timeout=3):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if any(needle in t for t in api.texts()):
            return True
        time.sleep(0.02)
    raise AssertionError(f"never saw {needle!r} in {api.texts()}")


def _risky_bot(make, tmp_path, approve_by_text=True):
    bot, api, llm = make([call("write_file", json.dumps({"path": str(tmp_path / "x.txt"), "content": "hi"})), "Done."])
    bot.app.cfg["files"] = {"allowed_dirs": [str(tmp_path)]}
    bot.app.cfg.setdefault("telegram", {})["approve_by_text"] = approve_by_text
    bot.app.registry.get("write_file").ctx.config["files"] = {"allowed_dirs": [str(tmp_path)]}
    return bot, api, llm


def test_typed_yes_approves(make, tmp_path):
    bot, api, _ = _risky_bot(make, tmp_path)
    t = threading.Thread(target=drain, args=(bot,)); t.start()
    bot.handle_update(msg("save hi to x.txt"))
    _await_text(api, "Allow?")
    bot.handle_update(msg("yes please", uid=2))   # typed approval on the poller thread
    t.join(5)
    assert (tmp_path / "x.txt").read_text() == "hi" and api.texts()[-1] == "Done."
    assert "✅ Allowed." in api.texts()


def test_typed_no_cancels(make, tmp_path):
    bot, api, llm = _risky_bot(make, tmp_path)
    t = threading.Thread(target=drain, args=(bot,)); t.start()
    bot.handle_update(msg("save hi to x.txt"))
    _await_text(api, "Allow?")
    bot.handle_update(msg("no, cancel that", uid=2))
    t.join(5)
    assert not (tmp_path / "x.txt").exists() and "❌ Cancelled." in api.texts()
    assert "declined" in [m for m in llm.calls[-1]["messages"] if m["role"] == "tool"][0]["content"]


def test_ambiguous_reply_keeps_waiting(make, tmp_path):
    bot, api, _ = _risky_bot(make, tmp_path)
    t = threading.Thread(target=drain, args=(bot,)); t.start()
    bot.handle_update(msg("save hi to x.txt"))
    _await_text(api, "Allow?")
    bot.handle_update(msg("hmm maybe", uid=2))     # unclear -> must NOT approve
    _await_text(api, "clear yes or no")
    assert not (tmp_path / "x.txt").exists()
    bot.handle_update(msg("yes", uid=3))           # now a clear yes
    t.join(5)
    assert (tmp_path / "x.txt").read_text() == "hi"


def test_voice_note_approves(make, tmp_path):
    bot, api, _ = make([call("write_file", json.dumps({"path": str(tmp_path / "x.txt"), "content": "hi"})), "Done."])
    bot.app.cfg["files"] = {"allowed_dirs": [str(tmp_path)]}
    bot.app.registry.get("write_file").ctx.config["files"] = {"allowed_dirs": [str(tmp_path)]}
    bot.transcriber = lambda audio, name: "yeah go ahead"
    t = threading.Thread(target=drain, args=(bot,)); t.start()
    bot.handle_update(msg("save hi to x.txt"))
    _await_text(api, "Allow?")
    # a voice note while a confirm is pending is transcribed off the worker and answers the approval
    bot.handle_update({"update_id": 7, "message": {"message_id": 7, "chat": {"id": ME, "type": "private"},
                                                   "from": {"id": ME}, "voice": {"file_id": "F9"}}})
    t.join(5)
    assert (tmp_path / "x.txt").read_text() == "hi" and "✅ Allowed." in api.texts()


def test_text_approval_can_be_disabled(make, tmp_path):
    bot, api, _ = _risky_bot(make, tmp_path, approve_by_text=False)
    t = threading.Thread(target=drain, args=(bot,)); t.start()
    bot.handle_update(msg("save hi to x.txt"))
    _await_text(api, "Allow?")
    bot.handle_update(msg("yes", uid=2))           # disabled -> must not approve; points to the button
    _await_text(api, "Tap ✅ Yes")
    assert not (tmp_path / "x.txt").exists()
    # the turn is still waiting; approve via the button to finish cleanly
    q = [m for m in api.sent if "Allow?" in m["text"]][0]
    bot.handle_update(press(q["reply_markup"]["inline_keyboard"][0][0]["callback_data"]))
    t.join(5)


def test_voice_note_gets_spoken_reply(make, monkeypatch):
    bot, api, _ = make(["Here is your answer."])
    bot.app.cfg.setdefault("telegram", {})["voice_replies"] = True
    bot.transcriber = lambda audio, name: "what's the time"
    sent_voice = []
    monkeypatch.setattr(bot.api, "send_voice", lambda chat_id, path: sent_voice.append((chat_id, path)), raising=False)
    monkeypatch.setattr("jarvis.speech_out.to_voice_ogg",
                        lambda text, out, **k: (open(out, "wb").write(b"ogg") or True))
    bot.handle_update({"update_id": 8, "message": {"message_id": 8, "chat": {"id": ME, "type": "private"},
                                                   "from": {"id": ME}, "voice": {"file_id": "F2"}}})
    drain(bot)
    assert "Here is your answer." in api.texts() and sent_voice and sent_voice[0][0] == ME


def test_text_turn_has_no_voice_reply(make, monkeypatch):
    bot, api, _ = make(["Text answer."])
    bot.app.cfg.setdefault("telegram", {})["voice_replies"] = True
    sent_voice = []
    monkeypatch.setattr(bot.api, "send_voice", lambda chat_id, path: sent_voice.append(path), raising=False)
    bot.handle_update(msg("hello"))
    drain(bot)
    assert "Text answer." in api.texts() and sent_voice == []   # typed input -> no spoken reply


def test_pair_code_is_stable_across_restarts_and_forgiving(make, tmp_path):
    bot, api, _ = make(["ok"], allowed=())
    code = bot.pair_code
    bot._save()
    bot2 = TelegramBot(bot.app, api, state_path=str(tmp_path / "tg.json"))
    assert bot2.pair_code == code              # Tony restarting (self-update) doesn't change the code
    bot2.handle_update(msg(f"pair {code[:3]} {code[3:]}"))   # no slash, a space in the middle
    assert bot2.authorized(ME)
    bot3 = TelegramBot(bot.app, api, state_path=str(tmp_path / "tg.json"))
    bot3.paired.clear()
    bot3.handle_update(msg(bot3.pair_code))   # just the six digits
    assert bot3.authorized(ME)


def test_wrong_codes_lock_out_and_rotate(make):
    bot, api, _ = make(["ok"], allowed=())
    first = bot.pair_code
    wrong = "000000" if first != "000000" else "111111"
    for _ in range(7):
        bot.handle_update(msg(f"/pair {wrong}"))
    assert sum("Wrong pairing code" in t for t in api.texts()) == 5      # then ignored
    bot.handle_update(msg(f"/pair {first}"))
    assert not bot.authorized(ME)              # locked out even with the right code
    for u in range(100, 104):                  # other accounts guessing too: the code changes
        for _ in range(5):
            bot.handle_update(msg(f"/pair {wrong}", user=u))
    assert bot.pair_code != first


def test_telegram_status_skill(make, monkeypatch, tmp_path):
    from jarvis.integrations import telegram as tg
    from jarvis.skills.base import SkillContext
    from jarvis.skills.telegram_skill import TelegramStatus
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert "BotFather" in TelegramStatus(SkillContext(config={})).run()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    bot, api, _ = make(["ok"], allowed=())
    bot._running = True
    bot.username = "AkwasiTonyBot"
    monkeypatch.setattr(tg, "CURRENT", bot)
    out = TelegramStatus(SkillContext(config={})).run()
    assert f"/pair {bot.pair_code}" in out and "@AkwasiTonyBot" in out and "NOT BotFather" in out


def test_pairing_code_question_is_answered_directly_without_the_model(make, monkeypatch):
    from jarvis.integrations import telegram as tg
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    bot, api, llm = make(["the model should not be asked"], allowed=())
    bot._running, bot.username = True, "AkwasiTonyBot"
    monkeypatch.setattr(tg, "CURRENT", bot)
    for q in ("give me a pairing code for telegram", "What's my Telegram pairing code?", "pair code", "connect telegram",
              "is telegram working"):
        out = bot.app.agent.run(q)
        assert f"/pair {bot.pair_code}" in out, q
    assert llm.calls == []
    assert bot.app.agent._direct_answer("what's the weather in Kumasi") is None


def test_key_sent_on_telegram_is_deleted_from_the_chat_and_saved(make, monkeypatch, tmp_path):
    saved = {}
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: saved.setdefault(k, v) and tmp_path / "env")
    bot, api, llm = make(["not called"])
    key = "csk-" + "a1b2c3d4" * 5
    u = msg(f"add this {key}")
    u["message"]["message_id"] = 77
    bot.handle_update(u)
    drain(bot)
    assert ("deleteMessage", {"chat_id": ME, "message_id": 77}) in api.calls
    assert saved == {"CEREBRAS_API_KEY": key} and "Saved your CEREBRAS_API_KEY" in api.texts()[-1] and llm.calls == []


def test_tony_says_he_is_on_it_and_shows_each_step(make, tmp_path):
    bot, api, llm = make([call("web_search", json.dumps({"query": "cedi exchange rate"})), "The cedi is at 15.2 to the dollar."])
    bot.app.cfg["user"] = {"address_as": "Sir"}
    import jarvis.skills.web as web
    orig = web.WebSearch.run
    web.WebSearch.run = lambda self, query, max_results=5: "[1] r\nhttps://x\ns"
    try:
        bot.handle_update(msg("what's the cedi rate"))
        drain(bot)
    finally:
        web.WebSearch.run = orig
    progress = [p["text"] for m, p in api.calls if m == "sendMessage" and p["text"].startswith("⏳")]
    assert progress == ["⏳ On it, Sir: searching the web for cedi exchange rate…"]
    assert any(m == "deleteMessage" for m, _ in api.calls)              # removed once the answer arrives
    assert api.texts()[-1] == "The cedi is at 15.2 to the dollar."


def test_progress_phrases():
    from jarvis.agent.progress import describe
    assert describe("read_document", {"path": "Desktop/YouTube"}) == "reading the document: Desktop/YouTube"
    assert describe("make_video", {"topic": "Kofi"}).startswith("making the video")
    assert describe("some_new_tool") == "some new tool"
