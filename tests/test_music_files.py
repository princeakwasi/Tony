"""Music on the computer, free-licensed downloads, and no more 'downloads' that are really web pages."""
import contextlib

import pytest

from jarvis.skills import SkillContext, music
from jarvis.skills.base import SkillError


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    played = []
    monkeypatch.setattr(music, "open_with_player", lambda p: played.append(p))
    c = SkillContext(config={"python": {"workdir": str(tmp_path / "ws")}}, memory=None, router=None)
    c.played = played
    return c


def _songs(tmp_path):
    m = tmp_path / "Music" / "Ghana"
    m.mkdir(parents=True)
    for n in ("Sarkodie - Adonai.mp3", "Sarkodie_Lucky.m4a", "Black Sherif - Kwaku the Traveller.mp3", "notes.txt"):
        (m / n).write_bytes(b"x")
    return m


def test_find_music_matches_every_word(tmp_path):
    _songs(tmp_path)
    folders = [tmp_path / "Music"]
    assert sorted(p.name for p in music.find_music("sarkodie", folders)) == ["Sarkodie - Adonai.mp3", "Sarkodie_Lucky.m4a"]
    assert [p.name for p in music.find_music("sarkodie adonai", folders)] == ["Sarkodie - Adonai.mp3"]
    assert len(music.find_music("", folders)) == 3                     # every song, never the .txt


def test_play_my_music_one_song_and_shuffle(ctx, tmp_path, monkeypatch):
    _songs(tmp_path)
    monkeypatch.setattr(music, "music_folders", lambda: [tmp_path / "Music"])
    out = music.PlayMyMusic(ctx).run("kwaku traveller")
    assert "Kwaku the Traveller" in out and ctx.played[-1].name.endswith(".mp3")
    out = music.PlayMyMusic(ctx).run("any music")
    pl = ctx.played[-1]
    assert pl.suffix == ".m3u" and "3 song(s)" in out and pl.read_text().count(".m") >= 3


def test_play_my_music_nothing_found(ctx, monkeypatch, tmp_path):
    monkeypatch.setattr(music, "music_folders", lambda: [tmp_path])
    with pytest.raises(SkillError, match="play_music"):
        music.PlayMyMusic(ctx).run("sarkodie")


class R:
    def __init__(self, data=None, body=b""):
        self.data, self.body = data, body

    def json(self):
        return self.data

    def raise_for_status(self):
        pass

    def iter_bytes(self):
        yield self.body


SEARCH = {"response": {"docs": [
    {"identifier": "pirated-upload", "title": "x", "creator": "y", "licenseurl": ""},
    {"identifier": "ghost-label-001", "title": "Lagoon EP", "creator": ["Kofi Beats"],
     "licenseurl": "http://creativecommons.org/licenses/by-nc-sa/3.0/"}]}}
META = {"metadata": {"licenseurl": "http://creativecommons.org/licenses/by-nc-sa/3.0/"},
        "files": [{"name": "cover.jpg"}, {"name": "01 Lagoon.mp3", "title": "Lagoon", "size": "4000000"}]}


def test_only_free_licences_and_credit(ctx, monkeypatch, tmp_path):
    gets = []

    def get(url, **k):
        gets.append((url, k))
        return R(SEARCH if "advancedsearch" in url else META)

    @contextlib.contextmanager
    def stream(method, url, **k):
        assert url == "https://archive.org/download/ghost-label-001/01 Lagoon.mp3"
        yield R(body=b"ID3 mp3 bytes")
    monkeypatch.setattr(music.httpx, "get", get)
    monkeypatch.setattr(music.httpx, "stream", stream)
    out = music.DownloadFreeMusic(ctx).run("highlife")
    assert "“Lagoon” by Kofi Beats, CC BY-NC-SA 3.0" in out and "archive.org/details/ghost-label-001" in out
    saved = tmp_path / "Music" / "Tony" / "Kofi Beats - Lagoon.mp3"
    assert saved.read_bytes() == b"ID3 mp3 bytes" and ctx.played == [saved]
    assert "collection:(netlabels)" in gets[0][1]["params"]["q"]
    assert all("pirated-upload" not in u for u, _ in gets)          # unlicensed item never even opened


def test_commercial_artist_gets_the_honest_answer(ctx, monkeypatch):
    monkeypatch.setattr(music.httpx, "get", lambda url, **k: R({"response": {"docs": []}}))
    with pytest.raises(SkillError, match="usually aren.t free there.*play_music.*browser_download"):
        music.DownloadFreeMusic(ctx).run("Sarkodie")


def test_license_names():
    assert music.license_name("https://creativecommons.org/licenses/by/4.0/") == "CC BY 4.0"
    assert music.license_name("https://creativecommons.org/publicdomain/zero/1.0/") == "public domain"


def test_download_file_refuses_web_pages(ctx, monkeypatch, tmp_path):
    from jarvis.skills import download

    class Page(R):
        headers = {"content-type": "text/html; charset=utf-8"}
        url = "https://www.youtube.com/watch?v=abc"

    @contextlib.contextmanager
    def stream(method, url, **k):
        yield Page(body=b"<html>")
    monkeypatch.setattr(download.httpx, "stream", stream)
    with pytest.raises(SkillError, match="web page, not a downloadable file"):
        download.DownloadFile(ctx).run("https://www.youtube.com/watch?v=abc")
    assert not list((tmp_path / "ws").glob("*"))                     # nothing saved, no .part left behind
    out = download.DownloadFile(ctx).run("https://example.com/page.html")   # asked for a page: fine
    assert "Saved" in out
