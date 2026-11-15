"""A paid backup model whose credits ran out (OpenRouter 402): Tony asks for shorter answers when the balance still
pays for a useful one; otherwise he sets the model aside for a day and the free models carry on. It is never
'repaired' by switching it back on, and the user hears about it at most once a week."""
import time
from types import SimpleNamespace

from conftest import ScriptedLLM
from jarvis import repair
from jarvis.llm.router import Router


class Err402(Exception):
    status_code = 402

    def __init__(self, afford=None):
        tail = f" You requested up to 2000 tokens, but can only afford {afford}." if afford is not None else ""
        super().__init__("Error code: 402 - This request requires more credits, or fewer max_tokens." + tail)


class Paid(ScriptedLLM):
    def __init__(self, replies):
        super().__init__(replies, label="openrouter/llama-3.3-70b-instruct")
        self.params = {"max_tokens": 2000}
        self.caps = []

    def chat(self, messages, **k):
        self.caps.append(self.params.get("max_tokens"))
        return super().chat(messages, **k)


def test_a_low_balance_means_shorter_answers_not_no_answers():
    paid = Paid([Err402(afford=731), "Here you go."])
    router = Router({"chat": [paid]})
    assert router.chat("chat", [{"role": "user", "content": "hi"}]).content == "Here you go."
    assert paid.caps == [2000, 681]                                   # retried with what the balance pays for


def test_an_empty_balance_sets_the_model_aside_for_a_day_and_the_free_ones_answer():
    paid, free = Paid([Err402(afford=12)]), ScriptedLLM(["Free model here."], label="groq/gpt-oss-120b")
    router = Router({"chat": [paid, free]})
    assert router.chat("chat", [{"role": "user", "content": "hi"}]).content == "Free model here."
    st = router.state[paid.label]
    assert st.reason == "out of credits" and st.cooldown_until - router.clock() > 23 * 3600
    assert "out of credits" in router.why_unavailable("chat")


def test_out_of_credits_is_never_retested_or_switched_back_on():
    b = SimpleNamespace(label="openrouter/meta-llama/llama-3.3-70b-instruct", chat=lambda *a, **k: "OK")
    old_style = SimpleNamespace(reason="disabled: Error code: 402 - This request requires more credits",
                                cooldown_until=9e9, last_error="")
    app = SimpleNamespace(router=SimpleNamespace(chains={"chat": [b]}, state={b.label: old_style}))
    assert repair._models(app) == []                                  # no 'fix' that a cheap test would fake
    [p] = repair._credits(app)
    assert not p.fixable and "PAID backup model" in p.what and "openrouter.ai/settings/credits" in p.you


def test_the_user_hears_about_it_once_a_week_not_every_half_hour(memory, monkeypatch):
    p = repair.Problem("models.credits.x", "AI models", "x is a PAID backup model and its credits have run out",
                       you="nothing, unless you want it back", quiet_days=7)
    monkeypatch.setattr(repair, "find", lambda app, ctx=None: [p])
    app, said, t = SimpleNamespace(cfg={}, memory=memory), [], time.time()
    for day in range(10):
        repair.background(app, said.append, now=t + day * 86400)
    assert len(said) == 2 and "PAID backup model" in said[0]          # day 0 and day 7
