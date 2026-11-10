import json

import pytest

import jarvis.video_maker as vm


def test_parse_script_cleans_and_rejects_junk():
    d = vm.parse_script('Sure! {"title": "Hi", "scenes": [{"narration": " Hello   world "}, {"narration": ""}], "tags": ["a"]}')
    assert d["scenes"] == [{"narration": "Hello world", "image_prompt": "Hello world"}] and d["characters"] == {}
    assert vm.parse_script("no json here") is None
    assert vm.parse_script('{"title": "x", "scenes": []}') is None


def test_characters_repeated_in_picture_prompts():
    p = vm.full_image_prompt({"image_prompt": "Kofi climbs a tree"}, {"Kofi": "boy in yellow shirt", "Ama": "girl"}, "cartoon")
    assert "Kofi: boy in yellow shirt" in p and "Ama" not in p and p.endswith("Style: cartoon")


def test_captions_cover_the_whole_narration_in_order():
    caps = vm.caption_chunks("one two three four five six seven eight nine ten eleven twelve thirteen", 6.0)
    assert " ".join(c[0] for c in caps).split() == "one two three four five six seven eight nine ten eleven twelve thirteen".split()
    assert caps[0][1] == 0 and abs(caps[-1][2] - 6.0) < 1e-6
    assert all(a[2] == pytest.approx(b[1]) for a, b in zip(caps, caps[1:]))


class NoNet:
    def get(self, *a, **k):
        raise OSError("offline")

    def post(self, *a, **k):
        raise OSError("offline")


def test_full_pipeline_offline_makes_a_playable_video(tmp_path, monkeypatch):
    def tone(text, out, cfg):
        vm._run([vm.ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=1.2", str(out)])
        return "edge"
    monkeypatch.setattr(vm, "make_voice", tone)
    script = {"title": "Test Story", "description": "d", "tags": ["t"], "characters": {},
              "scenes": [{"narration": "First scene words here.", "image_prompt": "a"},
                         {"narration": "Second scene.", "image_prompt": "b"}]}
    info = vm.make_video("x", None, {"video": {"folder": str(tmp_path)}}, fmt="short", script=script, http=NoNet())
    folder = tmp_path / next(p.name for p in tmp_path.iterdir())
    assert {"video.mp4", "thumbnail.jpg", "youtube.txt", "script.json", "info.json"} <= {p.name for p in folder.iterdir()}
    assert info["format"] == "short" and info["pictures"] == ["card"] and 2 <= info["seconds"] <= 5
    assert "Kevin MacLeod" in info["description"]                         # music credit added automatically


class FakeResp:
    def __init__(self, code, body=None, headers=None):
        self.status_code, self._b, self.headers, self.text = code, body or {}, headers or {}, json.dumps(body or {})

    def json(self):
        return self._b


class FakeYT:
    def __init__(self, first=None):
        self.calls, self.first = [], first

    def post(self, url, **k):
        self.calls.append(("POST", url, k))
        if "thumbnails" in url:
            return FakeResp(200)
        return self.first or FakeResp(200, headers={"location": "https://upload/session"})

    def put(self, url, **k):
        self.calls.append(("PUT", url, k))
        return FakeResp(200, {"id": "abc123"})


def test_youtube_upload_private_with_metadata(tmp_path):
    (tmp_path / "video.mp4").write_bytes(b"x" * 100)
    info = {"title": "T", "description": "D", "tags": ["a"], "video": str(tmp_path / "video.mp4"), "thumbnail": ""}
    http = FakeYT()
    assert vm.youtube_upload(info, {"Authorization": "Bearer t"}, http=http) == "https://youtu.be/abc123"
    meta = http.calls[0][2]["json"]
    assert meta["status"]["privacyStatus"] == "private" and meta["status"]["containsSyntheticMedia"] is True
    assert http.calls[1][0] == "PUT" and http.calls[1][2]["content"] == b"x" * 100


def test_youtube_permission_error_explains_the_fix(tmp_path):
    (tmp_path / "video.mp4").write_bytes(b"x")
    err = FakeResp(403, {"error": {"message": "Request had insufficient authentication scopes.",
                                   "errors": [{"reason": "insufficientPermissions"}]}})
    with pytest.raises(vm.VideoError, match="jarvis google-auth"):
        vm.youtube_upload({"title": "T", "video": str(tmp_path / "video.mp4")}, {}, http=FakeYT(err))


def test_upload_needs_approval_and_make_video_is_offered_for_video_requests():
    import re

    from jarvis.skills.video import MakeVideo, YouTubeUpload
    assert YouTubeUpload.risky and not MakeVideo.risky
    assert re.search(MakeVideo.triggers, "make a cartoon for my youtube channel", re.I)
