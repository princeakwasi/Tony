import json
import time
from pathlib import Path

import pytest

from jarvis import appbuilder as ab

GOOD = {"dependencies": ["shared_preferences"], "files": {"lib/main.dart": "void main() {}\n"}}


class Model:
    """Stands in for the AI: returns queued code answers and records the prompts it was sent."""
    chains = {"writer": [1]}

    def __init__(self, answers):
        self.answers, self.prompts = list(answers), []

    def chat(self, role, messages, **kw):
        self.prompts.append(messages[0]["content"])
        a = self.answers.pop(0)
        return type("R", (), {"content": a if isinstance(a, str) else json.dumps(a)})()


class Tools:
    """Stands in for flutter: scripted results per command, recording what was run."""

    def __init__(self, tmp, analyze=(), build=()):
        self.tmp, self.calls = tmp, []
        self.analyze, self.build = list(analyze), list(build)

    def __call__(self, cmd, cfg, cwd=None, timeout=0, log_file=None, input_text=None):
        args = [str(c) for c in cmd[1:]]
        self.calls.append(" ".join(args[:3]))
        if args[:1] == ["create"]:
            proj = Path(args[-1])
            (proj / "lib").mkdir(parents=True)
            (proj / "test").mkdir()
            (proj / "pubspec.yaml").write_text("name: x\ndependencies:\n  flutter:\n    sdk: flutter\n")
            (proj / "lib" / "main.dart").write_text("// template")
            return 0, "created"
        if args[:2] == ["pub", "add"]:
            return (1, "Because x depends on nope_pkg which doesn't exist, version solving failed.") if args[2] == "nope_pkg" else (0, "")
        if args[:1] == ["analyze"]:
            return 0, (self.analyze.pop(0) if self.analyze else "No issues found!")
        if args[:2] == ["build", "apk"]:
            ok = self.build.pop(0) if self.build else True
            if ok is True:
                apk = Path(cwd) / "build" / "app" / "outputs" / "flutter-apk"
                apk.mkdir(parents=True, exist_ok=True)
                (apk / "app-release.apk").write_bytes(b"APK" * 1000)
                return 0, "Built build/app/outputs/flutter-apk/app-release.apk"
            return 1, ok
        return 0, ""


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = {"appbuilder": {"tools_dir": str(tmp_path / "tools"), "apps_dir": str(tmp_path / "apps")}}
    monkeypatch.setattr(ab, "missing", lambda c: [])
    return cfg, tmp_path


def test_description_to_apk_on_the_desktop(env, monkeypatch):
    cfg, tmp = env
    tools = Tools(tmp)
    monkeypatch.setattr(ab, "run", tools)
    said = []
    res = ab.build_app("Expense Tracker", "Track daily expenses with a list and totals", Model([GOOD]), cfg,
                       say=said.append, desktop=tmp / "Desktop")
    assert res["ok"] and res["apk"] == str(tmp / "Desktop" / "expense_tracker.apk") and res["rounds"] == 0
    assert (tmp / "apps" / "expense_tracker" / "lib" / "main.dart").read_text() == "void main() {}\n"
    assert "pub add shared_preferences" in tools.calls and not (tmp / "apps" / "expense_tracker" / "test").exists()
    assert any("slow part" in s for s in said)


def test_code_errors_are_sent_back_and_repaired_before_the_slow_build(env, monkeypatch):
    cfg, tmp = env
    tools = Tools(tmp, analyze=["  error • Undefined name 'foo' • lib/main.dart:3:5 • undefined_identifier"])
    monkeypatch.setattr(ab, "run", tools)
    fixed = {"dependencies": [], "files": {"lib/main.dart": "void main() { print(1); }\n", "lib/home.dart": "// h\n"}}
    model = Model([GOOD, fixed])
    res = ab.build_app("Notes", "A simple notes app with add and delete on one screen", model, cfg, say=lambda m: None,
                       desktop=tmp / "d")
    assert res["ok"] and res["rounds"] == 1
    assert "Undefined name 'foo'" in model.prompts[1] and "=== FILE: lib/main.dart ===" in model.prompts[1]
    assert tools.calls.count("build apk --release") == 1                     # only built once it checked clean
    assert (tmp / "apps" / "notes" / "lib" / "home.dart").is_file()


def test_gives_up_honestly_when_the_build_keeps_failing(env, monkeypatch):
    cfg, tmp = env
    boom = "FAILURE: Build failed with an exception.\n* What went wrong:\nExecution failed for task ':app:compileFlutterBuildRelease'."
    tools = Tools(tmp, build=[boom, boom, boom])
    monkeypatch.setattr(ab, "run", tools)
    res = ab.build_app("Game", "A tapping game that counts taps for ten seconds", Model([GOOD, GOOD, GOOD]), cfg,
                       say=lambda m: None, desktop=tmp / "d")
    assert not res["ok"] and "What went wrong" in res["note"] and res["rounds"] == ab.MAX_BUILD_FIXES
    assert tools.calls.count("build apk --release") == ab.MAX_BUILD_FIXES + 1 and Path(res["log"]).is_file()


def test_a_made_up_package_is_reported_to_the_model(env, monkeypatch):
    cfg, tmp = env
    monkeypatch.setattr(ab, "run", Tools(tmp))
    bad = {"dependencies": ["nope_pkg"], "files": {"lib/main.dart": "void main() {}\n"}}
    model = Model([bad, GOOD])
    assert ab.build_app("App", "An app that shows a list of ten quotes on one screen", model, cfg, say=lambda m: None,
                        desktop=tmp / "d")["ok"]
    assert "package 'nope_pkg' could not be added" in model.prompts[1]


def test_ai_output_is_sanitised():
    code = ab.parse_code('Here you go: ' + json.dumps({"dependencies": ["http", "Bad Name!", "flutter", "http"], "files": {
        "lib/main.dart": "void main(){}", "../../evil.dart": "x", "android/app/build.gradle": "x", "lib/a.txt": "x",
        "lib\\ui\\home.dart": "// ok"}}))
    assert code["dependencies"] == ["http"] and sorted(code["files"]) == ["lib/main.dart", "lib/ui/home.dart"]
    assert ab.parse_code('{"files": {"lib/other.dart": "x"}}') is None and ab.parse_code("no json") is None


def test_names_and_paths():
    assert ab.package_name("Bye-Bye Blur Status!") == "bye_bye_blur_status" and ab.package_name("3D Game") == "app_3d_game"
    cfg = {"appbuilder": {"tools_dir": "/x/My Tools"}}
    with pytest.raises(ab.AppBuildError, match="space in its path"):
        ab.setup(cfg, say=lambda m: None)


def test_not_installed_says_how_to_install(tmp_path):
    cfg = {"appbuilder": {"tools_dir": str(tmp_path / "none"), "apps_dir": str(tmp_path / "apps")}}
    with pytest.raises(ab.AppBuildError, match="jarvis app-setup"):
        ab.build_app("X", "anything at all here", Model([GOOD]), cfg)
    assert "Flutter" in ab.missing(cfg)


def test_one_build_at_a_time_and_the_result_is_announced(env, monkeypatch):
    cfg, tmp = env
    monkeypatch.setattr(ab, "JOBS", {})
    monkeypatch.setattr(ab, "run", Tools(tmp))
    monkeypatch.setattr(ab, "_desktop", lambda: tmp / "Desktop")
    told = []
    ab.start_job("Notes", "A simple notes app with add and delete on one screen", Model([GOOD]), cfg, told.append)
    for _ in range(100):
        if told:
            break
        time.sleep(0.05)
    assert told and "is built" in told[0] and "notes.apk" in told[0] and "built" in ab.job_status()
    ab.JOBS["slow"] = {"name": "Slow", "status": "running", "stage": "building", "started": time.time(), "result": None}
    with pytest.raises(ab.AppBuildError, match="one build at a time"):
        ab.start_job("Other", "x", Model([GOOD]), cfg, told.append)


def test_big_downloads_stream_to_disk_and_are_not_repeated(tmp_path):
    class Resp:
        status_code, headers = 200, {"content-length": str(3 << 20)}

        def iter_bytes(self, n):
            yield from [b"a" * (1 << 20)] * 3

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Http:
        calls = 0

        def stream(self, method, url, **k):
            Http.calls += 1
            return Resp()
    dest = tmp_path / "sdk.zip"
    ab.download("https://x/sdk.zip", dest, say=lambda m: None, http=Http())
    assert dest.stat().st_size == 3 << 20 and not dest.with_suffix(".zip.part").exists()
    ab.download("https://x/sdk.zip", dest, say=lambda m: None, http=Http())
    assert Http.calls == 1


def test_skills_offer_building_and_ask_first(tmp_path):
    import re

    from jarvis.skills.base import SkillContext
    from jarvis.skills.dev import AppTools, BuildAndroidApp
    assert BuildAndroidApp.risky and re.search(BuildAndroidApp.triggers, "build me an android app for my shop", re.I)
    ctx = SkillContext(config={"appbuilder": {"tools_dir": str(tmp_path / "none")}})
    assert "install the app-building tools" in BuildAndroidApp(ctx).describe_call({"name": "Shop"})
    assert "NOT installed" in AppTools(ctx).run("status") and AppTools(ctx).is_risky({"action": "install"})
    assert re.search(AppTools.direct, "how is the app build going?", re.I)


def test_setup_walks_every_step_once_and_skips_what_is_done(tmp_path, monkeypatch):
    cfg = {"appbuilder": {"tools_dir": str(tmp_path / "tools")}}
    t = tmp_path / "tools"
    ran, fetched = [], []
    monkeypatch.setattr(ab.shutil, "which", lambda n: "/usr/bin/git" if n == "git" else None)
    monkeypatch.delenv("JAVA_HOME", raising=False)
    suffix = ".bat" if ab.WIN else ""

    def run(cmd, cfg_, cwd=None, timeout=0, log_file=None, input_text=None):
        c = [str(x) for x in cmd]
        ran.append(" ".join(Path(c[0]).name.split(".")[:1] + c[1:3]))
        if c[:2] == ["git", "clone"]:
            (t / "flutter" / "bin").mkdir(parents=True)
            (t / "flutter" / "bin" / ("flutter" + suffix)).write_text("x")
        if "--licenses" in c:
            (t / "android-sdk" / "licenses").mkdir(parents=True, exist_ok=True)
            assert input_text and input_text.startswith("y\n")
        return 0, ""

    def download(url, dest, say=print, http=None):
        fetched.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("archive")

    def extract(archive, into):
        if "jdk" in archive.name:
            (into / "jdk-17.0.21+9" / "bin").mkdir(parents=True)
            (into / "jdk-17.0.21+9" / "bin" / ("java.exe" if ab.WIN else "java")).write_text("x")
        else:
            (into / "cmdline-tools" / "bin").mkdir(parents=True)
            (into / "cmdline-tools" / "bin" / ("sdkmanager" + suffix)).write_text("x")
    monkeypatch.setattr(ab, "run", run)
    monkeypatch.setattr(ab, "download", download)
    monkeypatch.setattr(ab, "_extract", extract)
    said = []
    assert ab.setup(cfg, say=said.append) is True and ab.missing(cfg) == []
    assert ran[0] == "git clone --depth" and any("--licenses" in r for r in ran) and any(r.startswith("flutter precache") for r in ran)
    assert len(fetched) == 2 and "adoptium" in fetched[0] and f"commandlinetools-" in fetched[1]
    assert (t / "jdk" / "bin").is_dir() and (t / "android-sdk" / "cmdline-tools" / "latest" / "bin").is_dir()
    ran.clear(); fetched.clear(); said.clear()
    ab.setup(cfg, say=said.append)                                   # run again: nothing is downloaded twice
    assert fetched == [] and "git clone --depth" not in ran and sum("already" in s for s in said) == 3


def test_a_build_installs_the_tools_itself_when_they_are_missing(tmp_path, monkeypatch):
    cfg = {"appbuilder": {"tools_dir": str(tmp_path / "tools"), "apps_dir": str(tmp_path / "apps")}}
    monkeypatch.setattr(ab, "JOBS", {})
    state = {"installed": False}
    monkeypatch.setattr(ab, "ready", lambda c: state["installed"])
    monkeypatch.setattr(ab, "setup", lambda c, say=print: state.update(installed=True) or True)
    monkeypatch.setattr(ab, "build_app", lambda *a, **k: {"ok": True, "apk": "x.apk", "project": "p", "rounds": 0,
                                                         "note": "built", "log": "l", "mb": 1})
    told = []
    ab.start_job("Notes", "A simple notes app with add and delete on one screen", Model([GOOD]), cfg, told.append)
    for _ in range(100):
        if len(told) >= 2:
            break
        time.sleep(0.05)
    assert state["installed"] and "Installing the app-building tools first" in told[0] and "is built" in told[1]
