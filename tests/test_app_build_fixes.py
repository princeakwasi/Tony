"""'Build failed with an exception. * What went wrong:' — Tony reads the real reason, applies the fix for it (memory,
Java, SDK levels, licences, locks, caches, downloads, lint, an outdated package) and builds again, by himself."""
from pathlib import Path

import pytest

from jarvis import appbuilder as ab
from test_appbuilder import GOOD, Model, Tools

GRADLE = """Running Gradle task 'assembleRelease'...

FAILURE: Build failed with an exception.

* What went wrong:
{what}

* Try:
> Run with --stacktrace option to get the stack trace.
> Get more help at https://help.gradle.org.

BUILD FAILED in 2m 3s
Gradle task assembleRelease failed with exit code 1"""

MEMORY = GRADLE.format(what="Execution failed for task ':app:mergeReleaseResources'.\n> Java heap space")
JAVA = GRADLE.format(what="Could not open cp_settings generic class cache for settings file\n"
                          "> BUG! exception in phase 'semantic analysis' in source unit '_BuildScript_' Unsupported "
                          "class file major version 65")
MINSDK = GRADLE.format(what="Execution failed for task ':app:processReleaseMainManifest'.\n> Manifest merger failed : "
                            "uses-sdk:minSdkVersion 21 cannot be smaller than version 23 declared in library "
                            "[:camera_android]")
COMPILESDK = GRADLE.format(what="Execution failed for task ':app:checkReleaseAarMetadata'.\n> 1 issue was found when "
                                "checking AAR metadata:\n  1.  Dependency 'androidx.core:core:1.15.0' requires libraries "
                                "and applications that depend on it to compile against version 35 or later of the "
                                "Android APIs.")
PLUGIN = GRADLE.format(what="A problem occurred configuring project ':flutter_local_notifications'.\n> Could not create "
                            "an instance of type com.android.build.api.variant.impl.LibraryVariantBuilderImpl.\n   > "
                            "Namespace not specified.")
NETWORK = GRADLE.format(what="Could not resolve all files for configuration ':app:releaseRuntimeClasspath'.\n> Could not "
                             "download kotlin-stdlib-1.9.0.jar\n   > Read timed out")
LINT = GRADLE.format(what="Execution failed for task ':app:lintVitalAnalyzeRelease'.\n> Lint found fatal errors")
LOCK = GRADLE.format(what="Timeout waiting to lock journal cache. It is currently in use by another Gradle instance.")
DISK = GRADLE.format(what="Execution failed for task ':app:compressReleaseAssets'.\n> java.io.IOException: There is not "
                          "enough space on the disk")
LICENSE = GRADLE.format(what="Failed to install the following Android SDK packages as some licences have not been "
                             "accepted.\n   platforms;android-35 Android SDK Platform 35")

KTS = """plugins {
    id("com.android.application")
    id("dev.flutter.flutter-gradle-plugin")
}

android {
    namespace = "com.tony.apps.purestatus"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    defaultConfig {
        applicationId = "com.tony.apps.purestatus"
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
    }
}
"""
GROOVY = KTS.replace(" = ", " ").replace('id("com.android.application")', 'id "com.android.application"')


def test_the_real_reason_is_read_not_just_the_heading():
    text = ab.failure_text(MINSDK)
    assert "minSdkVersion 21 cannot be smaller than version 23" in text and "Try" not in text


@pytest.mark.parametrize("out,kind", [(MEMORY, "memory"), (JAVA, "java"), (MINSDK, "sdk"), (COMPILESDK, "sdk"),
                                      (PLUGIN, "plugin"), (NETWORK, "network"), (LINT, "lint"), (LOCK, "lock"),
                                      (DISK, "disk"), (LICENSE, "license"),
                                      ("lib/main.dart:12:5: Error: Undefined name 'x'.\nFAILURE", "dart"),
                                      (GRADLE.format(what="Something nobody has seen"), "unknown")])
def test_diagnosis(out, kind):
    assert ab.diagnose(out)["kind"] == kind


def test_sdk_numbers_and_package_are_found():
    assert ab.diagnose(MINSDK)["min_sdk"] == 23
    assert ab.diagnose(COMPILESDK)["compile_sdk"] == 35
    assert ab.diagnose(PLUGIN)["package"] == "flutter_local_notifications"


@pytest.mark.parametrize("template,name", [(KTS, "build.gradle.kts"), (GROOVY, "build.gradle")])
def test_sdk_levels_are_set_in_either_gradle_language(tmp_path, template, name):
    f = tmp_path / "android" / "app" / name
    f.parent.mkdir(parents=True)
    f.write_text(template)
    assert ab.set_sdk_levels(tmp_path, 23, 35)
    text = f.read_text()
    if name.endswith(".kts"):
        assert "minSdk = 23" in text and "compileSdk = 35" in text
    else:
        assert "minSdk 23" in text and "compileSdk 35" in text
    assert "targetSdk" in text and "flutter.minSdkVersion" not in text
    assert ab.disable_release_lint(tmp_path) and "checkReleaseBuilds" in f.read_text()


def test_gradle_memory_fits_a_12gb_laptop(tmp_path):
    props = tmp_path / "android" / "gradle.properties"
    props.parent.mkdir(parents=True)
    props.write_text("org.gradle.jvmargs=-Xmx8G -XX:MaxMetaspaceSize=4G\nandroid.useAndroidX=true\n")
    assert ab.gradle_memory_gb(12 * 2**30) == 3 and ab.gradle_memory_gb(8 * 2**30) == 2
    assert ab.fit_gradle_memory(tmp_path, gb=3)
    text = props.read_text()
    assert "-Xmx3g" in text and "Xmx8G" not in text and "android.useAndroidX=true" in text
    ab.fit_gradle_memory(tmp_path, gb=3, low=True)
    assert "-Xmx2g" in props.read_text() and "org.gradle.daemon=false" in props.read_text()


# ---- the whole loop ----------------------------------------------------------------------------------------------

class GradleTools(Tools):
    """flutter create also writes the Android files, and stopping/cleaning/licences are recorded."""

    def __call__(self, cmd, cfg, cwd=None, timeout=0, log_file=None, input_text=None):
        args = [str(c) for c in cmd[1:]]
        if args[:1] == ["create"]:
            res = super().__call__(cmd, cfg, cwd, timeout, log_file, input_text)
            proj = Path(args[-1])
            (proj / "android" / "app").mkdir(parents=True)
            (proj / "android" / "app" / "build.gradle.kts").write_text(KTS)
            (proj / "android" / "gradle.properties").write_text("org.gradle.jvmargs=-Xmx8G\n")
            return res
        if str(cmd[0]).endswith(("gradlew", "gradlew.bat")) or "--licenses" in " ".join(args) or args[:1] in (
                ["clean"], ["config"]):
            self.calls.append(" ".join(args[:3]) or str(cmd[0]))
            return 0, ""
        return super().__call__(cmd, cfg, cwd, timeout, log_file, input_text)


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = {"appbuilder": {"tools_dir": str(tmp_path / "tools"), "apps_dir": str(tmp_path / "apps")}}
    monkeypatch.setattr(ab, "missing", lambda c: [])
    monkeypatch.setattr(ab, "_sleep", lambda s: None)
    monkeypatch.setattr(ab, "gradle_memory_gb", lambda ram=None: 3)
    return cfg, tmp_path


def build(env, monkeypatch, results, answers=(GOOD,)):
    cfg, tmp = env
    tools = GradleTools(tmp, build=list(results))
    monkeypatch.setattr(ab, "run", tools)
    said = []
    res = ab.build_app("PureStatus", "A status saver app that lists and shares statuses", Model(list(answers)), cfg,
                       say=said.append, desktop=tmp / "Desktop", ios=False)
    return res, tools, said, tmp / "apps" / "purestatus"


def test_memory_failure_is_fixed_without_touching_the_code(env, monkeypatch):
    res, tools, said, proj = build(env, monkeypatch, [MEMORY, True])
    assert res["ok"] and "less memory" in res["note"]
    props = (proj / "android" / "gradle.properties").read_text()
    assert "org.gradle.daemon=false" in props and "Xmx8G" not in props


def test_min_sdk_failure_raises_the_setting_and_builds(env, monkeypatch):
    res, tools, said, proj = build(env, monkeypatch, [MINSDK, True])
    assert res["ok"] and "minSdk = 23" in (proj / "android" / "app" / "build.gradle.kts").read_text()


def test_downloads_failing_are_retried(env, monkeypatch):
    res, *_ = build(env, monkeypatch, [NETWORK, NETWORK, True])
    assert res["ok"] and res["rounds"] == 2


def test_java_mismatch_switches_to_java_17(env, monkeypatch):
    got = []
    monkeypatch.setattr(ab, "install_jdk17", lambda cfg, say=None: got.append(1))
    res, tools, *_ = build(env, monkeypatch, [JAVA, True])
    assert res["ok"] and got and any(c.startswith("config --jdk-dir") for c in tools.calls)


def test_an_outdated_package_is_replaced(env, monkeypatch):
    with_pkg = {"dependencies": ["flutter_local_notifications"], "files": {"lib/main.dart": "void main() {}\n"}}
    model_answers = [with_pkg, GOOD]
    res, tools, said, proj = build(env, monkeypatch, [PLUGIN, True], answers=model_answers)
    assert res["ok"] and any("pub remove flutter_local_notifications" in c for c in tools.calls)


def test_unknown_failures_go_to_the_ai_with_the_android_files(env, monkeypatch):
    weird = GRADLE.format(what="Something nobody has seen before in :app")
    fix = {"android_files": {"android/gradle.properties": "org.gradle.jvmargs=-Xmx3g\nandroid.useAndroidX=true\n",
                             "android/../evil.gradle": "x"}}
    res, tools, said, proj = build(env, monkeypatch, [weird, True], answers=[GOOD, fix])
    assert res["ok"] and "android.useAndroidX=true" in (proj / "android" / "gradle.properties").read_text()
    assert not (proj / "evil.gradle").exists()


def test_disk_full_stops_and_says_exactly_what_to_do(env, monkeypatch):
    res, *_ = build(env, monkeypatch, [DISK])
    assert not res["ok"] and "Free at least 5 GB" in res["note"]


def test_a_failure_shows_the_real_reason_and_what_was_tried(env, monkeypatch):
    weird = GRADLE.format(what="Something nobody has seen before")
    res, *_ = build(env, monkeypatch, [weird] * 10, answers=[GOOD, "{}", "{}", "{}", "{}"])
    assert not res["ok"] and "Something nobody has seen before" in res["note"] and "What I tried" in res["note"]
    assert "Claude" not in res["note"]


def test_build_again_carries_on_with_the_same_code(env, monkeypatch):
    res, tools, said, proj = build(env, monkeypatch, [DISK])
    (proj / "lib" / "main.dart").write_text("// kept from last time\n")
    res, tools, said, proj = build(env, monkeypatch, [True], answers=[])        # no AI needed to start again
    assert res["ok"] and any("Carrying on" in s for s in said)
    assert (proj / "lib" / "main.dart").read_text() == "// kept from last time\n"


def test_build_again_by_name_needs_no_description(env, monkeypatch):
    cfg, tmp = env
    build(env, monkeypatch, [DISK])
    assert ab.previous_description(cfg, "PureStatus").startswith("A status saver app")
    from jarvis.skills.base import SkillContext
    from jarvis.skills.dev import BuildAndroidApp as BuildApp
    started = []
    monkeypatch.setattr(ab, "start_job", lambda name, desc, router, cfg_, notify: started.append(desc) or {})
    BuildApp(SkillContext(config=cfg, memory=None, router=None)).run(name="PureStatus")
    assert started and started[0].startswith("A status saver app")


def test_the_message_never_sends_them_to_claude_code(env, monkeypatch):
    cfg, tmp = env
    monkeypatch.setattr(ab, "JOBS", {})
    monkeypatch.setattr(ab, "run", GradleTools(tmp, build=[DISK]))
    monkeypatch.setattr(ab, "_desktop", lambda: tmp / "Desktop")
    said = []
    import threading
    done = threading.Event()
    ab.start_job("PureStatus", "A status saver app that lists and shares statuses", Model([GOOD]), cfg,
                 lambda m: (said.append(m), done.set()))
    assert done.wait(10)
    assert "Claude" not in said[-1] and "build PureStatus again" in said[-1]
