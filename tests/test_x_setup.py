import httpx

from jarvis.integrations import x_setup


class FakeHTTP:
    def __init__(self, status, body, headers=None):
        self.status, self.body, self.headers, self.calls = status, body, headers or {}, []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers))
        return httpx.Response(self.status, json=self.body, headers=self.headers, request=httpx.Request("GET", url))


def _run(http, keys=("ck", "cs", "tk", "ts")):
    it, said = iter(keys), []
    return x_setup.run(ask_secret=lambda _: next(it), say=said.append, http=http), said


def test_saves_keys_only_when_x_accepts_them(monkeypatch):
    saved = {}
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: saved.setdefault(k, v) and "env")
    http = FakeHTTP(200, {"data": {"username": "akwasi"}}, {"x-access-level": "read-write"})
    code, said = _run(http)
    assert code == 0 and saved == dict(zip(x_setup.KEYS, ("ck", "cs", "tk", "ts")))
    assert http.calls[0][1]["Authorization"].startswith("OAuth ") and any("@akwasi" in s for s in said)
    assert not any("READ-ONLY" in s for s in said)


def test_rejected_or_missing_keys_save_nothing(monkeypatch):
    saved = {}
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: saved.setdefault(k, v))
    code, said = _run(FakeHTTP(401, {"title": "Unauthorized", "detail": "Unauthorized"}))
    assert code == 1 and not saved and any("401" in s for s in said)
    code, _ = _run(FakeHTTP(200, {}), keys=("ck", "", "tk", "ts"))
    assert code == 1 and not saved


def test_read_only_keys_warn(monkeypatch):
    monkeypatch.setattr("jarvis.config.set_env_value", lambda k, v: "env")
    code, said = _run(FakeHTTP(200, {"data": {"username": "akwasi"}}, {"x-access-level": "read"}))
    assert code == 0 and any("READ-ONLY" in s for s in said)
