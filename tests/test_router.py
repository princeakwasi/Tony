import pytest

from conftest import ScriptedLLM
from jarvis.llm.client import AssistantMessage
from jarvis.llm.router import AllProvidersFailed, PartialStreamError, Router, classify


class FakeErr(Exception):
    def __init__(self, status, msg="boom", retry_after=None):
        super().__init__(msg)
        self.status_code = status
        self.response = type("R", (), {"headers": {"retry-after": str(retry_after)} if retry_after else {}})()


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(round(s, 2))
        self.t += s


def router(chains, **kw):
    c = Clock()
    return Router(chains, clock=c, sleep=c.sleep, today=lambda: "2026-11-05", **kw), c


def test_classify():
    assert classify(FakeErr(429, retry_after=7)) == ("rate_limit", 7.0)
    assert classify(Exception('quota exceeded, "retryDelay": "31s"')) == ("rate_limit", 31.0)
    assert classify(FakeErr(429, 'please retry after 12 seconds'))[1] == 12.0
    assert classify(FakeErr(401))[0] == "disable" and classify(FakeErr(404))[0] == "disable"
    assert classify(FakeErr(400))[0] == "bad_request" and classify(FakeErr(503))[0] == "transient"
    assert classify(TimeoutError())[0] == "transient"


def test_rate_limit_falls_over_and_cools_down():
    groq = ScriptedLLM([FakeErr(429, retry_after=30), "groq again"], label="groq/big")
    gem = ScriptedLLM(["gemini 1", "gemini 2"], label="gemini/flash")
    r, c = router({"chat": [groq, gem]})
    assert r.chat("chat", []).content == "gemini 1" and c.slept == []
    assert r.chat("chat", []).content == "gemini 2" and len(groq.calls) == 1  # groq skipped while cooling down
    c.t += 31
    assert r.chat("chat", []).content == "groq again"


def test_waits_when_everyone_is_briefly_rate_limited():
    a = ScriptedLLM([FakeErr(429, retry_after=5), "a ok"], label="groq/a")
    b = ScriptedLLM([FakeErr(429, retry_after=8)], label="gemini/b")
    r, c = router({"chat": [a, b]}, max_wait=20)
    assert r.chat("chat", []).content == "a ok" and c.slept == [5.05]


def test_gives_up_instead_of_long_wait():
    a = ScriptedLLM([FakeErr(429, retry_after=120)], label="groq/a")
    r, c = router({"chat": [a]}, max_wait=20)
    with pytest.raises(AllProvidersFailed, match="rate_limit"):
        r.chat("chat", [])
    assert c.slept == []


def test_transient_retried_once_on_same_backend():
    a = ScriptedLLM([FakeErr(503), "recovered"], label="groq/a")
    r, c = router({"chat": [a]})
    assert r.chat("chat", []).content == "recovered" and c.slept == [0.5]


def test_unreachable_provider_does_not_make_user_wait():
    ollama = ScriptedLLM([ConnectionError("refused"), ConnectionError("refused")], label="ollama/qwen")
    r, c = router({"chat": [ollama]})
    with pytest.raises(AllProvidersFailed, match="transient"):
        r.chat("chat", [])
    assert c.slept == [0.5]  # just the one quick retry, no 20s cooldown wait


def test_bad_key_disables_backend():
    bad = ScriptedLLM([FakeErr(401, "invalid api key")], label="groq/a")
    ok = ScriptedLLM(["x", "y"], label="gemini/b")
    r, c = router({"chat": [bad, ok]})
    r.chat("chat", [])
    c.t += 600
    r.chat("chat", [])
    assert len(bad.calls) == 1 and any("disabled: invalid api key" in s for s in r.stats())


def test_client_side_rpm_budget_spreads_load():
    groq = ScriptedLLM(["g1", "g2", "g3"], label="groq/big")
    gem = ScriptedLLM(["m1"], label="gemini/flash")
    r, c = router({"chat": [groq, gem]}, limits={"groq": {"rpm": 2}})
    assert [r.chat("chat", []).content for _ in range(3)] == ["g1", "g2", "m1"]
    c.t += 61
    assert r.chat("chat", []).content == "g3"


def test_daily_budget_exhausted_is_reported():
    groq = ScriptedLLM(["g1"], label="groq/big")
    r, c = router({"chat": [groq]}, limits={"groq": {"rpd": 1}})
    r.chat("chat", [])
    with pytest.raises(AllProvidersFailed, match="daily request budget used up"):
        r.chat("chat", [])
    assert "1/1 today" in r.stats()[0]


def test_no_silent_restart_after_partial_stream():
    class Flaky:
        label = "groq/a"

        def chat(self, messages, stream_cb=None, **kw):
            stream_cb("Hello wor")
            raise FakeErr(503)

    other = ScriptedLLM(["should not be used"], label="gemini/b")
    r, _ = router({"chat": [Flaky(), other]})
    shown = []
    with pytest.raises(PartialStreamError):
        r.chat("chat", [], stream_cb=shown.append)
    assert shown == ["Hello wor"] and other.calls == []


def test_bad_request_moves_on_without_penalty():
    a = ScriptedLLM([FakeErr(400, "tools not supported"), "a later"], label="ollama/small")
    b = ScriptedLLM(["b"], label="groq/big")
    r, _ = router({"chat": [a, b]})
    assert r.chat("chat", []).content == "b"
    assert r.chat("chat", []).content == "a later"  # not cooled down


class APITimeoutError(Exception):
    pass


def test_timeout_is_not_retried_on_the_same_provider():
    slow = ScriptedLLM([APITimeoutError("Request timed out."), "should not be reached"], label="ollama/m")
    backup = ScriptedLLM(["from backup"], label="groq/m")
    r, _ = router({"chat": [slow, backup]})
    assert r.chat("chat", [{"role": "user", "content": "hi"}]).content == "from backup"
    assert len(slow.calls) == 1  # moved on immediately instead of waiting out a second timeout


def test_dropped_connection_still_gets_one_retry():
    flaky = ScriptedLLM([ConnectionError("reset"), "second try"], label="groq/m")
    r, _ = router({"chat": [flaky]})
    assert r.chat("chat", [{"role": "user", "content": "hi"}]).content == "second try"
    assert len(flaky.calls) == 2


def test_role_spec_timeout_overrides_provider_timeout(monkeypatch):
    from jarvis.llm.router import build_router
    cfg = {"providers": {"ollama": {"base_url": "http://x/v1", "api_key_env": None, "timeout": 300}},
           "roles": {"chat": [{"provider": "ollama", "model": "m", "timeout": 60}]},
           "offline": {"chat": {"provider": "ollama", "model": "m"}}}
    r = build_router(cfg)
    assert r._modes["online"]["chat"][0]._client.timeout == 60
    assert r._modes["offline"]["chat"][0]._client.timeout == 300


class RateLimited(Exception):
    def __init__(self, retry_after):
        super().__init__("rate limit")
        self.status_code = 429
        self.response = type("R", (), {"headers": {"retry-after": str(retry_after)}})()


def test_heavy_job_waits_longer_for_rate_limits():
    groq = ScriptedLLM([RateLimited(60), "written after waiting"], label="groq/m")
    r, clock = router({"chat": [groq]}, max_wait=20)
    with pytest.raises(AllProvidersFailed):  # normal chat gives up after 20s
        r.chat("chat", [{"role": "user", "content": "hi"}])
    groq2 = ScriptedLLM([RateLimited(60), "written after waiting"], label="groq/m")
    r2, clock2 = router({"chat": [groq2]}, max_wait=20)
    assert r2.chat("chat", [{"role": "user", "content": "x"}], max_wait=120).content == "written after waiting"
    assert sum(clock2.slept) >= 60


def test_skip_local_never_uses_ollama_unless_it_is_all_there_is():
    groq = ScriptedLLM([RateLimited(600)], label="groq/m")
    local = ScriptedLLM(["weak local post"], label="ollama/m")
    r, _ = router({"chat": [groq, local]})
    with pytest.raises(AllProvidersFailed):
        r.chat("chat", [{"role": "user", "content": "x"}], skip_local=True)
    assert local.calls == []
    only_local = ScriptedLLM(["offline answer"], label="ollama/m")
    r2, _ = router({"chat": [only_local]})
    assert r2.chat("chat", [{"role": "user", "content": "x"}], skip_local=True).content == "offline answer"


def test_failure_is_explained_in_plain_words_with_when_each_model_is_back():
    from jarvis.llm.router import friendly
    groq = ScriptedLLM([FakeErr(429, retry_after=7200)], label="groq/openai/gpt-oss-120b")
    orouter = ScriptedLLM([FakeErr(402, "This request requires more credits, or fewer max_tokens")],
                          label="openrouter/meta-llama/llama-3.3-70b-instruct")
    r, c = router({"chat": [groq, orouter]}, max_wait=20)
    with pytest.raises(AllProvidersFailed) as e:
        r.chat("chat", [])
    msg = friendly(e.value)
    assert "Groq (gpt-oss-120b): free allowance used up for now, back in 2.0 hours" in msg
    assert "Openrouter (llama-3.3-70b-instruct): out of credits" in msg and "Try again in about 2.0 hours" in msg
    with pytest.raises(AllProvidersFailed) as e2:      # asked again while everything is still cooling down
        r.chat("chat", [])
    assert "back in 2.0 hours" in friendly(e2.value) and "cooling down" not in friendly(e2.value)


def test_out_of_credits_is_not_retried_every_minute():
    assert classify(FakeErr(402, "requires more credits")) == ("disable", None)


def test_refused_requests_are_explained_too():
    from jarvis.llm.router import friendly
    groq = ScriptedLLM([FakeErr(429, retry_after=480)], label="groq/openai/gpt-oss-120b")
    small = ScriptedLLM([FakeErr(413, "Request too large for model: tokens per minute (TPM): Limit 8000, Requested 9512")],
                        label="groq/openai/gpt-oss-20b")
    lite = ScriptedLLM([FakeErr(400, "Invalid JSON payload received. Unknown name additionalProperties")],
                       label="gemini/gemini-3.1-flash-lite")
    r, c = router({"chat": [groq, small, lite]}, max_wait=20)
    with pytest.raises(AllProvidersFailed) as e:
        r.chat("chat", [])
    msg = friendly(e.value)
    assert "Groq (gpt-oss-20b): the request was too big for its free tier" in msg
    assert "Gemini (gemini-3.1-flash-lite): it refused the request [bad_request: " in msg and "additionalProperties" in msg


def test_too_large_request_is_retried_without_old_conversation():
    seen = []

    class Small(ScriptedLLM):
        def chat(self, messages, **k):
            seen.append(len(messages))
            return super().chat(messages, **k)
    small = Small([FakeErr(413, "Request too large: tokens per minute (TPM): Limit 8000, Requested 9512"), "short answer"],
                  label="groq/gpt-oss-20b")
    r, c = router({"chat": [small]})
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "old"}, {"role": "assistant", "content": "old a"},
            {"role": "user", "content": "new question"}]
    assert r.chat("chat", msgs).content == "short answer" and seen == [4, 2]


def test_local_model_setting_replaces_the_small_default(monkeypatch):
    from jarvis.config import load_config
    from jarvis.llm.router import build_router
    for k in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "NVIDIA_API_KEY", "CEREBRAS_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    cfg = load_config("config.yaml")
    assert build_router(cfg).describe()["chat"] == ["ollama/qwen2.5:3b-instruct"]
    cfg["local_model"] = "qwen2.5:7b-instruct"
    r = build_router(cfg, offline=True)
    assert r.describe()["chat"] == ["ollama/qwen2.5:7b-instruct"] and r.describe()["vision"] == ["ollama/qwen2.5vl:3b"]


def test_only_local_left_when_every_online_model_is_out():
    cloud = ScriptedLLM([FakeErr(429, retry_after=600)], label="groq/a")
    local = ScriptedLLM(["from the laptop"], label="ollama/small")
    r, c = router({"chat": [cloud, local]})
    assert r.only_local_left("chat") is False
    assert r.chat("chat", []).content == "from the laptop"
    assert r.only_local_left("chat") is True


def test_local_model_command_switches_then_removes_the_old_one(monkeypatch, tmp_path, capsys):
    from jarvis import cli
    calls, saved = [], {}
    monkeypatch.setattr("subprocess.call", lambda cmd, **k: calls.append(cmd) or 0)
    monkeypatch.setattr("shutil.which", lambda n: "/usr/bin/ollama")
    monkeypatch.setattr("jarvis.config.set_user_setting", lambda k, v: saved.update({k: v}))
    monkeypatch.setattr("jarvis.config.load_config", lambda *a, **k: {})
    import types
    monkeypatch.setattr("psutil.virtual_memory", lambda: types.SimpleNamespace(total=16 * 2**30))   # not this machine's
    assert cli._local_model(["qwen2.5:7b-instruct", "--remove-old"]) == 0
    assert calls == [["ollama", "pull", "qwen2.5:7b-instruct"], ["ollama", "rm", "qwen2.5:3b-instruct"]]   # pull first
    assert saved == {"local_model": "qwen2.5:7b-instruct"} and "Removed the old model" in capsys.readouterr().out
