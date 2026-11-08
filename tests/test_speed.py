from types import SimpleNamespace

from jarvis.llm.client import LLMClient
from jarvis.llm.router import build_router


class _Completions:
    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        msg = SimpleNamespace(content="hi", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)


def _fake(client):
    comp = _Completions()
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    return comp


def test_model_params_are_sent_as_extra_body():
    c = LLMClient("groq", "http://x", "openai/gpt-oss-120b", "k", params={"reasoning_effort": "low"})
    comp = _fake(c)
    c.chat([{"role": "user", "content": "ping"}])
    assert comp.kwargs["extra_body"] == {"reasoning_effort": "low"}


def test_no_params_means_no_extra_body():
    c = LLMClient("groq", "http://x", "m", "k")
    comp = _fake(c)
    c.chat([{"role": "user", "content": "ping"}])
    assert "extra_body" not in comp.kwargs


def test_router_reads_params_from_config(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    cfg = {"providers": {"groq": {"base_url": "http://x", "api_key_env": "GROQ_API_KEY"}},
           "roles": {"chat": [{"provider": "groq", "model": "m", "params": {"reasoning_effort": "low"}}]},
           "offline": {}}
    r = build_router(cfg)
    assert r.chains["chat"][0].params == {"reasoning_effort": "low"}


def test_registry_warm_embeds_every_skill_once():
    from jarvis.llm.embed import Embedder
    from jarvis.skills.registry import SkillRegistry

    calls = []

    class Backend:
        def embed(self, texts):
            calls.append(len(texts))
            return [[1.0, 0.0] for _ in texts]

    class S:
        def __init__(self, n):
            self.name, self.description, self.keywords, self.always_offer = n, f"does {n}", "", False

    reg = SkillRegistry.__new__(SkillRegistry)
    reg.skills = {n: S(n) for n in ("a", "b", "c")}
    reg.embedder = Embedder(Backend())
    reg.warm()
    reg.warm()  # cached: no second backend call
    assert calls == [3]
