"""'Play music' really plays something (and says so only when it's verified), instead of pressing play/pause."""
import pytest

from jarvis.skills import SkillContext
from jarvis.skills import music
from jarvis.skills.base import SkillError

RESULTS = ('var ytInitialData = {"contents":[{"videoRenderer":{"videoId":"abcdEFGH123","thumbnail":{"thumbnails":[{"url":"x"}]},'
           '"title":{"runs":[{"text":"Afrobeats Mix 2026 \\u0026 Amapiano"}]}}},{"reelItemRenderer":{"videoId":"SHORTxxxxxx"}},'
           '{"videoRenderer":{"videoId":"zzzzYYYY999","title":{"runs":[{"text":"Second"}]}}}]};')


class Http:
    def __init__(self, text):
        self.text, self.calls = text, []

    def get(self, url, **k):
        self.calls.append((url, k))
        return type("R", (), {"text": self.text})()


def test_youtube_search_parses_videos_not_shorts():
    out = music.youtube_search("afrobeats", http=Http(RESULTS))
    assert out == [{"id": "abcdEFGH123", "title": "Afrobeats Mix 2026 & Amapiano"}, {"id": "zzzzYYYY999", "title": "Second"}]
    assert music.youtube_search("x", http=Http("<html>Before you continue to YouTube</html>")) == []


@pytest.mark.parametrize("q", ["", "any music", "some music", "music", "any music you see", "something", "songs please"])
def test_generic_requests(q):
    assert music.GENERIC.match(q)


@pytest.mark.parametrize("q", ["Sarkodie", "gospel", "worship songs", "Black Sherif"])
def test_specific_requests(q):
    assert not music.GENERIC.match(q)


class Browser:
    def __init__(self, result):
        self.result, self.urls = result, []

    def play(self, url):
        self.urls.append(url)
        return self.result


@pytest.fixture
def setup(monkeypatch, memory):
    ctx = SkillContext(config={"browser": {"mode": "edge"}}, memory=memory, router=None)
    import jarvis.integrations.browser as br
    import jarvis.skills.browser_skills as bs
    monkeypatch.setattr(bs.OpenEdgeWindow, "run", lambda self, url="": "open")
    state = {"browser": Browser({"playing": True, "title": "Gospel Mix", "url": "u"})}
    monkeypatch.setattr(br, "get_browser", lambda c: state["browser"])
    monkeypatch.setattr(music, "youtube_search", lambda q, **k: [{"id": "abcdEFGH123", "title": f"{q} video"}])
    opened = []
    monkeypatch.setattr(music.webbrowser, "open", lambda u: opened.append(u))
    return ctx, state, opened


def test_plays_and_confirms(setup):
    ctx, state, _ = setup
    out = music.PlayMusic(ctx).run("gospel")
    assert out.startswith("Playing now: Gospel Mix") and state["browser"].urls == ["https://www.youtube.com/watch?v=abcdEFGH123"]


def test_any_music_uses_what_the_user_likes(setup, memory):
    ctx, state, _ = setup
    memory.upsert_fact("User likes highlife music.", source="auto")
    assert music.PlayMusic(ctx)._default_query() == "highlife music mix"


def test_any_music_without_known_taste(setup):
    ctx, _, _ = setup
    assert music.PlayMusic(ctx)._default_query().startswith("top hits mix")


def test_not_playing_is_said_honestly(setup):
    ctx, state, _ = setup
    state["browser"] = Browser({"playing": False, "title": "Gospel Mix", "why": "it stayed paused"})
    out = music.PlayMusic(ctx).run("gospel")
    assert "isn't playing yet" in out and "Playing now" not in out


def test_no_edge_falls_back_to_the_users_browser(setup, monkeypatch):
    ctx, _, opened = setup
    import jarvis.skills.browser_skills as bs

    def no_edge(self, url=""):
        raise SkillError("Microsoft Edge wasn't found")
    monkeypatch.setattr(bs.OpenEdgeWindow, "run", no_edge)
    out = music.PlayMusic(ctx).run("gospel")
    assert opened == ["https://www.youtube.com/watch?v=abcdEFGH123&autoplay=1"] and "press play" in out


def test_search_blocked_uses_youtube_search_page(setup, monkeypatch):
    ctx, state, _ = setup
    monkeypatch.setattr(music, "youtube_search", lambda q, **k: [])
    monkeypatch.setattr(music, "_search_via_web", lambda c, q: [])
    music.PlayMusic(ctx).run("black sherif")
    assert state["browser"].urls == ["https://www.youtube.com/results?search_query=black+sherif"]


def test_media_control_no_longer_claims_to_start_music():
    from jarvis.skills.media import MediaControl
    assert "can't start music" in MediaControl.description and "play_music" in MediaControl.description
