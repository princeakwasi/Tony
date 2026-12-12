"""Telegram replies appear as Tony writes them (like the user's Jarvis): one message, edited as the text streams in,
then set to the finished answer."""
from jarvis.integrations.telegram import LiveReply

ME = 111


class FakeAPI:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def call(self, method, **p):
        self.calls.append((method, p))
        if method in self.fail:
            raise RuntimeError(f"Telegram {method} failed: Too Many Requests")
        return {"message_id": 7} if method == "sendMessage" else True

    def methods(self):
        return [m for m, _ in self.calls]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_the_answer_appears_and_grows_in_one_message():
    api, clock = FakeAPI(), Clock()
    live = LiveReply(api, ME, clock=clock)
    live("Accra is ")
    clock.t = 0.3
    live("sunny today, ")                 # too soon after the last update: waits
    clock.t = 1.2
    live("31°C.")
    assert api.methods() == ["sendMessage", "editMessageText"]
    assert api.calls[0][1]["text"] == "Accra is" and api.calls[1][1]["text"] == "Accra is sunny today, 31°C."
    assert live.finish("Accra is sunny today, 31°C.") is True and len(api.calls) == 2    # already showing: no edit


def test_the_finished_answer_replaces_what_streamed():
    api, clock = FakeAPI(), Clock()
    live = LiveReply(api, ME, clock=clock)
    live("I can't do th")
    assert live.finish("Done, Sir: your stats show 120 views today.") is True
    assert api.calls[-1] == ("editMessageText", {"chat_id": ME, "message_id": 7,
                                                 "text": "Done, Sir: your stats show 120 views today.",
                                                 "link_preview_options": {"is_disabled": True}})


def test_nothing_streamed_means_the_normal_send():
    api = FakeAPI()
    assert LiveReply(api, ME).finish("Hello Sir") is False and api.calls == []


def test_a_long_answer_stops_updating_and_is_sent_in_full():
    api, clock = FakeAPI(), Clock()
    live = LiveReply(api, ME, clock=clock)
    live("x" * 5000)
    clock.t = 5
    live("more")
    assert api.methods() == ["sendMessage"] and api.calls[0][1]["text"].endswith(" …")
    assert live.finish("x" * 5000 + "more") is False                  # the caller sends it split, as usual
    assert api.methods() == ["sendMessage", "deleteMessage"]


def test_a_failed_final_edit_falls_back_to_a_new_message():
    api, clock = FakeAPI(fail={"editMessageText"}), Clock()
    live = LiveReply(api, ME, clock=clock)
    live("partial")
    assert live.finish("The full answer.") is False and api.methods()[-1] == "deleteMessage"


def test_a_telegram_turn_streams_into_one_message(monkeypatch):
    import threading
    from types import SimpleNamespace

    from jarvis.integrations.telegram import TelegramBot
    api = FakeAPI()

    class StreamingAgent:
        def run(self, text, progress=None, stream=None):
            for part in ("It is ", "12:30 ", "in London, Sir."):
                stream(part)
            return "It is 12:30 in London, Sir."
    bot = TelegramBot.__new__(TelegramBot)
    bot.api, bot.name = api, "Tony"
    bot.app = SimpleNamespace(cfg={}, agent=StreamingAgent(), lock=threading.Lock())
    sent = []
    bot.send = lambda chat, text, buttons=None: sent.append(text)
    bot._agent_turn(ME, "what's the time in London?")
    texts = [p["text"] for m, p in api.calls if m in ("sendMessage", "editMessageText")]
    assert texts[0] == "It is" and texts[-1] == "It is 12:30 in London, Sir." and sent == []


def test_streaming_can_be_switched_off():
    import threading
    from types import SimpleNamespace

    from jarvis.integrations.telegram import TelegramBot
    api, got = FakeAPI(), {}

    class Agent:
        def run(self, text, progress=None, stream=None):
            got["stream"] = stream
            return "Hi Sir."
    bot = TelegramBot.__new__(TelegramBot)
    bot.api, bot.name = api, "Tony"
    bot.app = SimpleNamespace(cfg={"telegram": {"stream_replies": False}}, agent=Agent(), lock=threading.Lock())
    sent = []
    bot.send = lambda chat, text, buttons=None: sent.append(text)
    bot._agent_turn(ME, "hi")
    assert got["stream"] is None and sent == ["Hi Sir."]
