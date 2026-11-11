import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest
import yaml

from jarvis import appbuilder as ab
from jarvis import cloudbuild as cb


def _zip(name, data):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, data)
    return b.getvalue()


class FakeGitHub:
    """Just enough of GitHub's API: a user, an empty-then-initialised repo, the git data API, one finished run."""

    def __init__(self, ios_ok=True):
        self.calls, self.blobs, self.tree, self.ios_ok, self.repo = [], {}, None, ios_ok, False

    def request(self, method, url, headers=None, json=None, params=None, **kw):
        path = url.replace(cb.API, "")
        self.calls.append((method, path))
        j = lambda body, code=200: httpx.Response(code, json=body, request=httpx.Request(method, url))
        if path == "/user":
            return j({"login": "princeakwasi"})
        if path == "/repos/princeakwasi/tony-app-tip-calc" and method == "GET":
            return j({"default_branch": "main"}) if self.repo else j({"message": "Not Found"}, 404)
        if path == "/user/repos":
            assert json["private"] is True and json["auto_init"] is True
            self.repo = True
            return j({}, 201)
        if path.endswith("/git/ref/heads/main"):
            return j({"object": {"sha": "base"}})
        if path.endswith("/git/commits/base"):
            return j({"tree": {"sha": "t0"}})
        if path.endswith("/git/blobs"):
            sha = f"b{len(self.blobs)}"
            self.blobs[sha] = json["content"]
            return j({"sha": sha}, 201)
        if path.endswith("/git/trees"):
            self.tree = json["tree"]
            return j({"sha": "t1"}, 201)
        if path.endswith("/git/commits"):
            return j({"sha": "c1"}, 201)
        if path.endswith("/git/refs/heads/main"):
            return j({})
        if path.endswith("/actions/runs"):
            return j({"workflow_runs": [{"id": 7, "status": "completed", "html_url": "https://github.com/x/runs/7"}]})
        if path.endswith("/runs/7/jobs"):
            return j({"jobs": [{"name": "android", "conclusion": "success"},
                               {"name": "ios", "conclusion": "success" if self.ios_ok else "failure"}]})
        if path.endswith("/runs/7/artifacts"):
            arts = [{"id": 1, "name": "android"}] + ([{"id": 2, "name": "ios"}] if self.ios_ok else [])
            return j({"artifacts": arts})
        if path.endswith("/artifacts/1/zip"):
            return httpx.Response(200, content=_zip("app-release.apk", b"APK"), request=httpx.Request(method, url))
        if path.endswith("/artifacts/2/zip"):
            return httpx.Response(200, content=_zip("app-unsigned.ipa", b"IPA"), request=httpx.Request(method, url))
        raise AssertionError(f"unexpected {method} {path}")


def project(tmp_path):
    p = tmp_path / "tip_calc"
    (p / "lib").mkdir(parents=True)
    (p / "lib" / "main.dart").write_text("void main() {}")
    (p / "pubspec.yaml").write_text("name: tip_calc\n")
    (p / "build" / "app").mkdir(parents=True)
    (p / "build" / "app" / "huge.bin").write_bytes(b"x" * 10)        # build output: never uploaded
    (p / ".dart_tool").mkdir()
    (p / ".dart_tool" / "cache").write_text("x")
    return p


def test_iphone_and_android_come_back_from_the_cloud(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)
    gh = FakeGitHub()
    out = cb.build_in_cloud(project(tmp_path), "tip_calc", tmp_path / "Desktop", say=lambda m: None, http=gh)
    assert Path(out["ios"]).read_bytes() == b"IPA" and out["ios"].endswith("tip_calc-iphone-unsigned.ipa")
    assert Path(out["android"]).read_bytes() == b"APK" and out["failed"] == []
    paths = sorted(t["path"] for t in gh.tree)
    assert paths == [".github/workflows/tony-build.yml", "lib/main.dart", "pubspec.yaml"]
    assert ("POST", "/user/repos") in gh.calls


def test_a_failed_iphone_build_is_reported_with_the_link(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)
    out = cb.build_in_cloud(project(tmp_path), "tip_calc", tmp_path / "Desktop", say=lambda m: None,
                            http=FakeGitHub(ios_ok=False))
    assert out["ios"] == "" and out["failed"] == ["ios"] and "runs/7" in out["url"]


def test_the_build_workflow_is_valid_and_builds_both():
    wf = yaml.safe_load(cb.WORKFLOW)
    assert set(wf["jobs"]) == {"android", "ios"} and wf["jobs"]["ios"]["runs-on"].startswith("macos")
    steps = " ".join(str(s.get("run", "")) for s in wf["jobs"]["ios"]["steps"])
    assert "--no-codesign" in steps and "Payload" in steps


def test_bad_token_says_which_permissions():
    class Http:
        def request(self, method, url, **kw):
            return httpx.Response(401, json={"message": "Bad credentials"}, request=httpx.Request(method, url))
    with pytest.raises(cb.CloudBuildError, match="workflow"):
        cb.GitHub("x", Http()).req("GET", "/user")


def test_without_a_token_the_app_still_builds_for_android_and_says_how_to_get_iphone(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    res = ab._with_cloud({"ok": True, "apk": "a.apk"}, tmp_path, "x", tmp_path, lambda m: None, ios=True)
    assert res["ok"] and "GitHub token" in res["ios_note"]


def test_cloud_android_rescues_a_failed_laptop_build(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)
    monkeypatch.setattr(cb, "build_in_cloud", lambda *a, **k: {"ios": "x.ipa", "android": "x-cloud.apk", "failed": [], "url": ""})
    res = ab._with_cloud({"ok": False, "apk": "", "note": "the build kept failing"}, tmp_path, "x", tmp_path,
                         lambda m: None, ios=True)
    assert res["ok"] and res["apk"] == "x-cloud.apk" and res["ipa"] == "x.ipa" and "Sideloadly" in res["ios_note"]


def test_a_pasted_github_token_is_caught():
    from jarvis.config import find_secret
    assert find_secret("my token github_pat_" + "A1b2" * 15)[0] == "GITHUB_TOKEN"
    assert find_secret("here ghp_" + "x" * 36)[0] == "GITHUB_TOKEN"
