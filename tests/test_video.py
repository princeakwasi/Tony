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
    assert "Kofi: boy in yellow shirt" in p and "Ama" not in p and p.startswith("cartoon, Kofi") and p.endswith("Style: cartoon")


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
    with pytest.raises(vm.VideoError, match="connect my Google account"):
        vm.youtube_upload({"title": "T", "video": str(tmp_path / "video.mp4")}, {}, http=FakeYT(err))


def test_upload_needs_approval_and_make_video_is_offered_for_video_requests():
    import re

    from jarvis.skills.video import MakeVideo, YouTubeUpload
    assert YouTubeUpload.risky and not MakeVideo.risky
    assert re.search(MakeVideo.triggers, "make a cartoon for my youtube channel", re.I)


def test_pollinations_waits_out_the_free_rate_limit():
    waits, n = [], {"i": 0}

    class Http:
        def get(self, url, **k):
            n["i"] += 1
            if n["i"] == 1:
                return type("R", (), {"status_code": 402, "headers": {}, "text": "Free limit reached. Retry after 29s"})()
            return type("R", (), {"status_code": 200, "headers": {"content-type": "image/jpeg"}, "text": "", "content": b"jpg"})()
    assert vm.image_pollinations("cat", 64, 64, 1, http=Http(), sleep=waits.append) == b"jpg"
    assert waits == [31]


def test_animation_quota_falls_back_to_camera_movement(tmp_path, monkeypatch):
    calls = []

    def anim(img, motion, fmt, cfg, out, seconds=3.0):
        calls.append(img.name)
        if len(calls) == 1:
            vm._run([vm.ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "testsrc2=size=896x512:rate=24:duration=1",
                     "-pix_fmt", "yuv420p", str(out)])
            return out
        raise vm.QuotaUsed("today's free Hugging Face GPU time is used up")
    monkeypatch.setattr(vm, "animate_ltx", anim)
    monkeypatch.setattr(vm, "make_voice", lambda t, o, c: (vm._run([vm.ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                                                                      "sine=duration=1", str(o)]), "edge")[1])
    script = {"title": "T", "characters": {}, "scenes": [{"narration": f"Scene {i}.", "image_prompt": "x"} for i in range(3)]}
    info = vm.make_video("x", None, {"video": {"folder": str(tmp_path)}}, script=script, http=NoNet())
    assert calls == ["scene_01.jpg", "scene_02.jpg"]          # stops asking once the allowance is used up
    assert info["animated_scenes"] == 1 and "used up" in info["animation_note"]


def test_picture_order_by_mode(monkeypatch):
    monkeypatch.setattr(vm, "local_ready", lambda: True)
    assert vm.picture_order({"mode": "offline"}) == ["local"]
    assert vm.picture_order({}) == ["gemini", "pollinations", "local"]          # auto: offline is the last resort
    assert vm.picture_order({"mode": "online"}) == ["gemini", "pollinations"]
    monkeypatch.setattr(vm, "local_ready", lambda: False)
    assert vm.picture_order({}) == ["gemini", "pollinations"]


def test_piper_voice_downloaded_once_from_the_right_place(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    got = []

    class Http:
        def get(self, url, **k):
            got.append(url)
            return type("R", (), {"status_code": 200, "content": b"model"})()
    p = vm.piper_model("en_US-ryan-high", http=Http())
    assert p.name == "en_US-ryan-high.onnx" and p.is_file()
    assert got[1] == "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/high/en_US-ryan-high.onnx"
    vm.piper_model("en_US-ryan-high", http=Http())
    assert len(got) == 2                                                     # cached, not downloaded again


def test_voice_falls_back_online_to_offline_to_system(tmp_path, monkeypatch):
    order = []
    monkeypatch.setattr(vm, "voice_edge", lambda *a: (order.append("edge"), (_ for _ in ()).throw(OSError("x")))[1])
    monkeypatch.setattr(vm, "voice_piper", lambda *a: order.append("piper"))
    assert vm.make_voice("hi", tmp_path / "a.mp3", {}) == "piper" and order == ["edge", "piper"]
    order.clear()
    assert vm.make_voice("hi", tmp_path / "a.mp3", {"mode": "offline"}) == "piper" and order == ["piper"]


def test_video_tools_skill(tmp_path, monkeypatch):
    import re

    from jarvis.skills.base import SkillContext
    from jarvis.skills.video import VideoSettings
    monkeypatch.setattr("jarvis.config.user_config_path", lambda: tmp_path / "config.yaml")
    ctx = SkillContext(config={"video": {}})
    s = VideoSettings(ctx)
    assert re.search(VideoSettings.triggers, "set up offline video tools", re.I)
    assert "Video mode: auto" in s.run("status") and "ffmpeg: built in" in s.run("status")
    assert "now 'offline'" in s.run("mode", "offline") and "offline" in (tmp_path / "config.yaml").read_text()
    assert s.is_risky({"action": "install_offline"}) and not s.is_risky({"action": "status"})
