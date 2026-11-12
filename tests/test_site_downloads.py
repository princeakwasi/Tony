"""Downloading what a website offers: real songs saved and played; fake buttons (programs, ad pages) refused."""
import pytest

from jarvis.integrations import browser as br
from jarvis.skills import SkillContext, music
from jarvis.skills.base import SkillError

MP3 = b"ID3\x03\x00\x00\x00" + b"\x00" * 100


@pytest.mark.parametrize("head,kind", [(MP3, "audio"), (b"\xff\xfb\x90\x00", "audio"), (b"\x00\x00\x00\x20ftypM4A ", "audio"),
                                       (b"RIFF\x00\x00\x00\x00WAVEfmt", "audio"), (b"%PDF-1.7", "pdf"), (b"MZ\x90\x00", "program"),
                                       (b"<!DOCTYPE html><html>", "page"), (b"  <html>", "page"), (b"PK\x03\x04", "zip"),
                                       (b"#!/bin/sh", "program"), (b"hello", "other")])
def test_sniff(head, kind):
    assert br.sniff(head) == kind


def test_place_routes_and_refuses(tmp_path):
    a, o = tmp_path / "Music", tmp_path / "Downloads"
    f = tmp_path / "x"
    f.write_bytes(MP3)
    r = br._place(f, "Sarkodie - Song", a, o, 10**7, "site")
    assert r["path"].endswith("Sarkodie - Song.mp3") and r["path"].startswith(str(a))     # extension added
    f.write_bytes(b"%PDF-1.4")
    assert br._place(f, "lyrics.pdf", a, o, 10**7, "site")["path"].startswith(str(o))
    for bad in (b"MZ\x90", b"<html>ad</html>", b"\x00\x01weird"):
        f.write_bytes(bad)
        with pytest.raises(br.BrowserError, match="deleted it"):
            br._place(f, "song.mp3", a, o, 10**7, "site")
    f.write_bytes(MP3)
    with pytest.raises(br.BrowserError, match="over the"):
        br._place(f, "big.mp3", a, o, 10, "site")


class Loc:
    def __init__(self, page, href=None, text=""):
        self.page, self.href, self.text = page, href, text

    def get_attribute(self, n, timeout=None):
        return self.href if n == "href" else None

    def inner_text(self, timeout=None):
        return self.text

    def click(self, timeout=None):
        self.page.clicked = True
        if self.page.on_click:
            self.page.on_click()


class Ctx:
    def __init__(self):
        self.pages = []

    def on(self, *a):
        pass

    def remove_listener(self, *a):
        pass


class Page:
    url = "https://free-songs.example/song/1"

    def __init__(self, loc_kw, on_click=None):
        self.loc_kw, self.on_click, self.clicked = loc_kw, on_click, False
        self.context = Ctx()
        self.context.pages = [self]

    def locator(self, sel):
        return type("L", (), {"first": Loc(self, **self.loc_kw)})()

    def get_by_text(self, t, exact=False):
        return self.locator(t)

    def on(self, *a):
        pass

    def remove_listener(self, *a):
        pass

    def wait_for_timeout(self, ms):
        pass


def test_non_download_targets_are_never_clicked(tmp_path):
    p = Page({"href": "/about", "text": "About us"})
    with pytest.raises(br.BrowserError, match="doesn't look like a download"):
        br.op_download(p, "About us", tmp_path / "M", tmp_path / "D")
    assert not p.clicked


def test_edge_saving_straight_to_downloads_is_picked_up(tmp_path):
    dl = tmp_path / "EdgeDownloads"
    dl.mkdir()
    (dl / "old.pdf").write_bytes(b"%PDF")
    p = Page({"href": "#", "text": "Download"}, on_click=lambda: (dl / "Sarkodie - New.mp3").write_bytes(MP3))
    r = br.op_download(p, "Download", tmp_path / "M", tmp_path / "D", wait_s=8, downloads_dir=dl)
    assert r["kind"] == "audio" and r["path"].endswith("Sarkodie - New.mp3") and not (dl / "Sarkodie - New.mp3").exists()
    assert (dl / "old.pdf").exists()                                  # files that were already there are untouched


def test_click_that_starts_nothing_says_so(tmp_path):
    p = Page({"href": "#", "text": "Download"})
    with pytest.raises(br.BrowserError, match="didn't start a download"):
        br.op_download(p, "Download", tmp_path / "M", tmp_path / "D", wait_s=1, downloads_dir=tmp_path / "none")


def test_browser_download_skill_plays_songs(monkeypatch, tmp_path):
    from jarvis.skills import browser_skills as bs
    played = []
    monkeypatch.setattr(music, "open_with_player", lambda p: played.append(p))
    monkeypatch.setattr(music, "tony_music_dir", lambda: tmp_path)

    class B:
        def download(self, target, a, o):
            return {"path": str(tmp_path / "Lagoon.mp3"), "kind": "audio", "size": 4 * 2**20, "from": "x"}
    ctx = SkillContext(config={}, memory=None, router=None)
    ctx._browser = B()
    out = bs.BrowserDownload(ctx).run("7")
    assert "Downloaded Lagoon.mp3 (4.0 MB)" in out and "playing" in out and played == [str(tmp_path / "Lagoon.mp3")]
    assert not bs.BrowserDownload.risky        # safe by design: only download-looking targets, files checked


def test_ccmixter_keeps_only_free_mp3s():
    data = [{"upload_name": "Sunny", "user_name": "DJ A", "license_url": "http://creativecommons.org/licenses/by/3.0/",
             "files": [{"download_url": "https://ccmixter.org/content/a/sunny.mp3",
                        "file_format_info": {"mime_type": "audio/mpeg"}}]},
            {"upload_name": "NoLicence", "user_name": "B", "license_url": "",
             "files": [{"download_url": "https://x/b.mp3"}]},
            {"upload_name": "OnlyZip", "user_name": "C", "license_url": "http://creativecommons.org/licenses/by/3.0/",
             "files": [{"download_url": "https://x/c.zip", "file_format_info": {"mime_type": "application/zip"}}]}]
    http = type("H", (), {"get": lambda self, url, **k: type("R", (), {"json": lambda s: data})()})()
    out = music.ccmixter_search("happy", http=http)
    assert [t["title"] for t in out] == ["Sunny"] and out[0]["artist"] == "DJ A"
