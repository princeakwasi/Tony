from jarvis.llm.embed import Embedder


class Backend:
    model = "nomic-embed-text"

    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return [[float(len(t)), 1.0] for t in texts]


DOCS = [f"skill number {i}: a long enough description to be worth keeping between runs" for i in range(5)]


def test_embeddings_survive_a_restart(tmp_path):
    path = str(tmp_path / "embed_cache.db")
    first = Backend()
    e1 = Embedder(first, cache_path=path)
    v1 = e1.embed(DOCS)
    assert len(first.calls) == 1
    second = Backend()                       # Tony restarted: a new process, an empty in-memory cache
    e2 = Embedder(second, cache_path=path)
    assert e2.embed(DOCS) == v1 and second.calls == []          # nothing re-embedded
    e2.embed(DOCS + ["one brand new skill description that has never been seen before now"])
    assert second.calls == [["one brand new skill description that has never been seen before now"]]


def test_short_questions_are_not_stored_and_models_do_not_mix(tmp_path):
    path = str(tmp_path / "embed_cache.db")
    e = Embedder(Backend(), cache_path=path)
    e.embed(["hi tony"] + DOCS[:1])
    other = Backend()
    other.model = "a-different-model"
    e2 = Embedder(other, cache_path=path)
    e2.embed(DOCS[:1])
    assert other.calls == [DOCS[:1]]                            # a different model's vectors are never reused
    again = Backend()
    Embedder(again, cache_path=path).embed(["hi tony"])
    assert again.calls == [["hi tony"]]                         # one-off questions aren't kept on disk


def test_a_broken_cache_never_stops_tony(tmp_path):
    bad = tmp_path / "dir_not_file"
    bad.mkdir()
    e = Embedder(Backend(), cache_path=str(bad))
    assert e.embed(DOCS[:2]) is not None
