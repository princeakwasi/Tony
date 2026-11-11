"""Tony builds Android apps himself.

  jarvis app-setup            one-time: installs Flutter, Java (if missing) and the Android SDK command-line tools
  build_android_app (skill)   description -> Flutter project -> AI-written Dart code -> check -> build -> fix -> APK

How a build goes (a fixed harness; the AI only writes and repairs Dart code):
  1. `flutter create` makes a standard, known-good Android project (the AI never writes Gradle/manifest boilerplate).
  2. The model returns JSON: the Dart files under lib/ and the pub packages it needs. Packages are added with
     `flutter pub add`, so versions always resolve.
  3. `flutter analyze` (seconds) finds code errors; the model repairs them, a few rounds at most.
  4. `flutter build apk` (minutes). If it fails, the error goes back to the model for one or two repairs.
  5. The APK is copied to the Desktop and Tony says so. If he can't get it to build, he says why.

Only Android: iPhone apps can only be compiled on a Mac. Paths: the toolkit must live in a folder WITHOUT spaces
(Flutter refuses otherwise), so on Windows it defaults to C:\\TonyTools and projects to C:\\TonyApps.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

import httpx

log = logging.getLogger(__name__)

WIN = os.name == "nt"
CMDLINE_TOOLS_BUILD = "11076708"
MAX_ANALYZE_FIXES, MAX_BUILD_FIXES = 4, 2
ANDROID_PACKAGES = ["platform-tools"]       # Gradle fetches the exact platform/build-tools the project asks for


class AppBuildError(RuntimeError):
    pass


# ---- where things live ---------------------------------------------------------------------

def tools_dir(cfg: dict) -> Path:
    d = ((cfg.get("appbuilder") or {}).get("tools_dir") or "").strip()
    return Path(d).expanduser() if d else (Path("C:/TonyTools") if WIN else Path("~/.jarvis/toolchain").expanduser())


def apps_dir(cfg: dict) -> Path:
    d = ((cfg.get("appbuilder") or {}).get("apps_dir") or "").strip()
    return Path(d).expanduser() if d else (Path("C:/TonyApps") if WIN else Path("~/TonyApps").expanduser())


def _exe(path: Path, name: str) -> Path:
    return path / (name + (".bat" if WIN else ""))


def flutter_bin(cfg: dict) -> Path:
    return _exe(tools_dir(cfg) / "flutter" / "bin", "flutter")


def sdk_dir(cfg: dict) -> Path:
    return tools_dir(cfg) / "android-sdk"


def sdkmanager_bin(cfg: dict) -> Path:
    return _exe(sdk_dir(cfg) / "cmdline-tools" / "latest" / "bin", "sdkmanager")


def java_home(cfg: dict) -> Path | None:
    """Our own JDK if we installed one, else a JDK 17+ already on this computer."""
    own = tools_dir(cfg) / "jdk"
    if (own / "bin" / ("java.exe" if WIN else "java")).is_file():
        return own
    env = os.environ.get("JAVA_HOME")
    for cand in ([Path(env)] if env else []) + ([Path(shutil.which("java")).resolve().parent.parent] if shutil.which("java") else []):
        java = cand / "bin" / ("java.exe" if WIN else "java")
        if java.is_file() and _java_major(java) >= 17:
            return cand
    return None


def _java_major(java: Path) -> int:
    try:
        out = subprocess.run([str(java), "-version"], capture_output=True, text=True, timeout=30)
        m = re.search(r'version "(\d+)', (out.stderr or "") + (out.stdout or ""))
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def build_env(cfg: dict) -> dict[str, str]:
    t = tools_dir(cfg)
    env = dict(os.environ)
    jh = java_home(cfg)
    if jh:
        env["JAVA_HOME"] = str(jh)
    env["ANDROID_HOME"] = env["ANDROID_SDK_ROOT"] = str(sdk_dir(cfg))
    env["PUB_CACHE"] = str(t / "pub-cache")
    env["GRADLE_USER_HOME"] = str(t / "gradle")
    env["FLUTTER_SUPPRESS_ANALYTICS"] = "true"
    env["CI"] = "true"                       # no interactive prompts, no "welcome" banner
    parts = [str(t / "flutter" / "bin"), str(sdk_dir(cfg) / "platform-tools")] + ([str(jh / "bin")] if jh else [])
    env["PATH"] = os.pathsep.join(parts + [env.get("PATH", "")])
    return env


def missing(cfg: dict) -> list[str]:
    out = []
    if not flutter_bin(cfg).is_file():
        out.append("Flutter")
    if java_home(cfg) is None:
        out.append("Java")
    if not sdkmanager_bin(cfg).is_file():
        out.append("Android SDK tools")
    elif not (sdk_dir(cfg) / "licenses").is_dir():
        out.append("Android licences")
    return out


def ready(cfg: dict) -> bool:
    return not missing(cfg)


# ---- running things --------------------------------------------------------------------------

def run(cmd: list[str], cfg: dict, cwd: Path | None = None, timeout: float = 3600, log_file: Path | None = None,
        input_text: str | None = None) -> tuple[int, str]:
    """Run a build tool to completion (no 30-second limit), capturing its output (and appending it to log_file)."""
    kw: dict[str, Any] = {"creationflags": 0x08000000} if WIN else {}
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=build_env(cfg), capture_output=True,
                           text=True, timeout=timeout, input=input_text, encoding="utf-8", errors="replace", **kw)
        out, code = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as e:
        out, code = f"{e.stdout or ''}\n(timed out after {timeout:.0f}s)", 124
    except OSError as e:
        out, code = f"couldn't run {cmd[0]}: {e}", 127
    if log_file:
        with open(log_file, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"\n$ {' '.join(str(c) for c in cmd)}\n{out}\n[exit {code}]\n")
    return code, out


def download(url: str, dest: Path, say: Callable[[str], None] = print, http=httpx) -> None:
    """Stream a large file to disk (resumable by re-running: a finished file is kept)."""
    if dest.is_file() and dest.stat().st_size > 1_000_000:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with http.stream("GET", url, follow_redirects=True, timeout=120) as r:
        if r.status_code != 200:
            raise AppBuildError(f"download failed ({r.status_code}): {url}")
        total, done, last = int(r.headers.get("content-length") or 0), 0, 0.0
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if time.time() - last > 5:
                    last = time.time()
                    say(f"  {done / 1e6:.0f} MB" + (f" of {total / 1e6:.0f} MB" if total else ""))
    tmp.replace(dest)


def _extract(archive: Path, into: Path) -> None:
    into.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
            if not WIN:   # zip files drop the executable bit
                for info in z.infolist():
                    mode = info.external_attr >> 16
                    if mode:
                        try:
                            os.chmod(into / info.filename, mode)
                        except OSError:
                            pass
    else:
        import tarfile
        with tarfile.open(archive) as t:
            t.extractall(into)


# ---- one-time setup --------------------------------------------------------------------------

def setup(cfg: dict, say: Callable[[str], None] = print) -> bool:
    """Install everything needed to build Android apps. Safe to run again: finished steps are skipped."""
    t = tools_dir(cfg)
    if " " in str(t):
        raise AppBuildError(f"the tools folder '{t}' has a space in its path; Flutter needs one without "
                            "(set it with: jarvis set appbuilder.tools_dir C:/TonyTools)")
    t.mkdir(parents=True, exist_ok=True)
    system = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(platform.system(), "linux")

    # 1. Flutter (git clone of the stable channel: small to fetch, updates itself)
    if not flutter_bin(cfg).is_file():
        if not shutil.which("git"):
            raise AppBuildError("git isn't installed; install it from git-scm.com and run this again")
        say("1/4 Downloading Flutter (about 1 GB with its tools)...")
        shutil.rmtree(t / "flutter", ignore_errors=True)
        code, out = run(["git", "clone", "--depth", "1", "-b", "stable", "https://github.com/flutter/flutter.git",
                         str(t / "flutter")], cfg, timeout=3600)
        if code:
            raise AppBuildError("couldn't download Flutter: " + out[-400:])
    else:
        say("1/4 Flutter: already installed.")

    # 2. Java (only if this computer has none that's new enough)
    if java_home(cfg) is None:
        say("2/4 Downloading Java 17 (about 190 MB)...")
        arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
        url = f"https://api.adoptium.net/v3/binary/latest/17/ga/{system}/{arch}/jdk/hotspot/normal/eclipse"
        archive = t / ("jdk.zip" if WIN else "jdk.tar.gz")
        download(url, archive, say)
        tmp = t / "jdk-unpack"
        shutil.rmtree(tmp, ignore_errors=True)
        _extract(archive, tmp)
        inner = next((p for p in tmp.iterdir() if p.is_dir()), None)
        if inner is None:
            raise AppBuildError("the Java download didn't unpack properly; run this again")
        if system == "mac" and (inner / "Contents" / "Home").is_dir():
            inner = inner / "Contents" / "Home"
        shutil.rmtree(t / "jdk", ignore_errors=True)
        shutil.move(str(inner), str(t / "jdk"))
        shutil.rmtree(tmp, ignore_errors=True)
        archive.unlink(missing_ok=True)
    else:
        say("2/4 Java: already on this computer.")

    # 3. Android SDK command-line tools
    if not sdkmanager_bin(cfg).is_file():
        say("3/4 Downloading the Android SDK tools (about 150 MB)...")
        osname = {"windows": "win", "mac": "mac", "linux": "linux"}[system]
        archive = t / "cmdline-tools.zip"
        download(f"https://dl.google.com/android/repository/commandlinetools-{osname}-{CMDLINE_TOOLS_BUILD}_latest.zip",
                 archive, say)
        tmp = t / "cmdline-unpack"
        shutil.rmtree(tmp, ignore_errors=True)
        _extract(archive, tmp)
        dest = sdk_dir(cfg) / "cmdline-tools" / "latest"
        shutil.rmtree(dest, ignore_errors=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp / "cmdline-tools"), str(dest))
        shutil.rmtree(tmp, ignore_errors=True)
        archive.unlink(missing_ok=True)
    else:
        say("3/4 Android SDK tools: already installed.")

    # 4. Licences, platform tools, and Flutter's own first-run downloads
    say("4/4 Accepting the Android licences and finishing Flutter's setup (several minutes)...")
    code, out = run([sdkmanager_bin(cfg), f"--sdk_root={sdk_dir(cfg)}", "--licenses"], cfg, input_text="y\n" * 80, timeout=900)
    if code:
        raise AppBuildError("couldn't accept the Android licences: " + out[-400:])
    code, out = run([sdkmanager_bin(cfg), f"--sdk_root={sdk_dir(cfg)}", *ANDROID_PACKAGES], cfg, input_text="y\n" * 20,
                    timeout=1800)
    if code:
        raise AppBuildError("couldn't install the Android platform tools: " + out[-400:])
    for args in (["config", "--no-analytics"], ["config", "--android-sdk", str(sdk_dir(cfg))],
                 ["config", "--no-enable-web", "--no-enable-linux-desktop", "--no-enable-windows-desktop",
                  "--no-enable-macos-desktop", "--no-enable-ios"],
                 ["precache", "--android", "--no-ios", "--no-web", "--no-linux", "--no-windows", "--no-macos"]):
        code, out = run([flutter_bin(cfg), *args], cfg, timeout=3600)
        if code and args[0] == "precache":
            raise AppBuildError("Flutter couldn't download its Android tools: " + out[-400:])
    left = missing(cfg)
    if left:
        raise AppBuildError("still missing after setup: " + ", ".join(left))
    say(f"Done. Tony can now build Android apps (tools are in {t}).")
    return True


# ---- the AI's part: write and repair Dart code -----------------------------------------------------

WRITE_PROMPT = """You are writing a complete Flutter app (Android) in Dart. It will be compiled exactly as you write it.

The app: {description}

Rules:
- Return JSON only: {{"dependencies": ["pub package names you import, besides flutter"],
                      "files": {{"lib/main.dart": "full Dart source", "lib/other.dart": "..."}}}}
- lib/main.dart must exist and contain main() and a MaterialApp. Use Material 3, clean simple screens.
- Complete, working code: no TODOs, no placeholders, no "..." and no pseudo-code. Null-safe modern Dart.
- Keep it small and solid: prefer zero or few packages. Only well-known pub.dev packages (e.g. shared_preferences,
  http, url_launcher, image_picker, share_plus, path_provider, intl). Don't use packages needing API keys or paid
  services, and don't invent package names.
- No platform (Kotlin/Swift) code, no native channels, no Firebase. Dart files under lib/ only.
- Store data on the device (shared_preferences) if the app needs to remember things."""

FIX_PROMPT = """This Flutter app does not compile. Fix it.

The app: {description}

Current files:
{files}

Errors from `{stage}`:
{errors}

Return JSON only, in the same shape as before, containing EVERY file under lib/ in full (not just the changed ones):
{{"dependencies": ["all pub packages imported"], "files": {{"lib/main.dart": "full corrected source", ...}}}}
Fix the reported errors properly (don't delete features to hide them). If a package is the problem, replace it with
plain Flutter code or a well-known package."""


def parse_code(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    files = d.get("files")
    if not isinstance(files, dict) or not str(files.get("lib/main.dart", "")).strip():
        return None
    clean = {}
    for path, content in files.items():
        p = str(path).replace("\\", "/").lstrip("/")
        if not p.startswith("lib/") or not p.endswith(".dart") or ".." in p.split("/") or not isinstance(content, str):
            continue
        clean[p] = content
    deps = [str(x).strip() for x in (d.get("dependencies") or []) if re.fullmatch(r"[a-z0-9_]{2,40}", str(x).strip())]
    deps = [x for x in dict.fromkeys(deps) if x not in ("flutter", "flutter_test", "cupertino_icons")]
    return {"files": clean, "dependencies": deps} if "lib/main.dart" in clean else None


def ask_code(router, prompt: str) -> dict:
    last = ""
    for role in ("writer", "chat"):
        if not getattr(router, "chains", {}).get(role):
            continue
        for _ in range(2):
            try:
                r = router.chat(role, [{"role": "user", "content": prompt}], json_mode=True, temperature=0.2, max_wait=120,
                                skip_local=True)
            except Exception as e:
                last = str(e)
                break
            code = parse_code(r.content or "")
            if code:
                return code
            last = "the model didn't return usable code"
    raise AppBuildError(f"my AI couldn't write the code ({last[:200]})")


def error_lines(output: str, limit: int = 60) -> str:
    """The lines of a tool's output that say what is wrong."""
    lines = (output or "").splitlines()
    keep = [ln.rstrip() for ln in lines if re.search(
        r"error[ :•-]|Error:|lib[/\\].*\.dart|FAILURE|What went wrong|Could not|cannot|isn't defined|not found|"
        r"Because .* depends on|version solving failed|Exception", ln)]
    keep = [k for k in dict.fromkeys(keep) if k.strip()]
    return "\n".join(keep[:limit]) or "\n".join(lines[-40:])


# ---- one build, start to finish -----------------------------------------------------------------

def package_name(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    s = s or "tony_app"
    return ("app_" + s if s[0].isdigit() else s)[:40]


def write_files(project: Path, code: dict) -> None:
    lib = project / "lib"
    for old in lib.rglob("*.dart"):          # the model returns every file each time: stale ones must go
        old.unlink()
    for rel, content in code["files"].items():
        target = project / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def add_packages(project: Path, deps: list[str], cfg: dict, logf: Path) -> str:
    """`flutter pub add` each new package. -> error text ('' when all resolved)."""
    try:
        have = (project / "pubspec.yaml").read_text(encoding="utf-8")
    except OSError:
        have = ""
    problems = []
    for d in deps:
        if re.search(rf"^\s+{re.escape(d)}:", have, re.M):
            continue
        code, out = run([flutter_bin(cfg), "pub", "add", d], cfg, cwd=project, timeout=600, log_file=logf)
        if code:
            problems.append(f"package '{d}' could not be added: {error_lines(out, 6)}")
    return "\n".join(problems)


def _with_cloud(res: dict, project: Path, pkg: str, desktop: Path | None, say: Callable[[str], None],
                ios: bool) -> dict:
    """Add the iPhone build (and a cloud copy of the Android one) from GitHub's computers, when a token is saved."""
    from jarvis import cloudbuild as cb
    res.setdefault("ipa", "")
    if not ios:
        return res
    if not cb.configured():
        res["ios_note"] = ("iPhone: not built (iPhone apps can only be compiled on a Mac; save a GitHub token so I can "
                           "build it on GitHub's cloud Macs)")
        return res
    try:
        say("Building the iPhone version on GitHub's cloud Macs (10-30 minutes)…")
        got = cb.build_in_cloud(project, pkg, desktop or _desktop(), say=say)
    except Exception as e:
        res["ios_note"] = f"iPhone: not built ({str(e)[:240]})"
        return res
    res["ipa"] = got.get("ios", "")
    if got.get("android") and not res.get("ok"):          # the cloud managed the Android build the laptop couldn't
        res.update(ok=True, apk=got["android"], note="built in the cloud")
    res["ios_note"] = ("iPhone: " + (f"built, {res['ipa']} (unsigned: install it with Sideloadly using your Apple ID, "
                                     "or sign it with an Apple Developer account for the App Store)" if res["ipa"]
                                     else f"the cloud build failed ({', '.join(got.get('failed') or ['unknown'])}): "
                                          f"{got.get('url', '')}"))
    return res


def build_app(name: str, description: str, router, cfg: dict, say: Callable[[str], None] = print,
              desktop: Path | None = None, ios: bool = True) -> dict:
    """Description -> installable APK. Returns {"ok", "apk", "project", "rounds", "note"}; raises AppBuildError when the
    tools aren't installed or the AI can't produce code at all."""
    if not ready(cfg):
        raise AppBuildError("the app-building tools aren't installed yet (missing: " + ", ".join(missing(cfg))
                            + "). Install them once with:  jarvis app-setup")
    pkg = package_name(name)
    root = apps_dir(cfg)
    if " " in str(root):
        raise AppBuildError(f"the apps folder '{root}' has a space in its path; set another with: jarvis set appbuilder.apps_dir C:/TonyApps")
    project = root / pkg
    root.mkdir(parents=True, exist_ok=True)
    logf = root / f"{pkg}.build.log"
    logf.write_text(f"Build of '{name}' started {time.strftime('%Y-%m-%d %H:%M')}\n{description}\n", encoding="utf-8")
    t0 = time.time()

    if not (project / "pubspec.yaml").is_file():
        say("Creating the project…")
        code, out = run([flutter_bin(cfg), "create", "--platforms", "android", "--org", "com.tony.apps", "--project-name",
                         pkg, "--no-pub", str(project)], cfg, timeout=900, log_file=logf)
        if code:
            raise AppBuildError("couldn't create the project: " + error_lines(out, 8))
    shutil.rmtree(project / "test", ignore_errors=True)     # the template's test refers to the template's app

    say("Writing the code…")
    code_ = ask_code(router, WRITE_PROMPT.format(description=description))
    rounds, note = 0, ""

    def repair(stage: str, errors: str) -> dict:
        files = "\n\n".join(f"--- {p} ---\n{c}" for p, c in code_["files"].items())[:24000]
        return ask_code(router, FIX_PROMPT.format(description=description, files=files, stage=stage, errors=errors[:5000]))

    # check (fast) and repair
    for attempt in range(MAX_ANALYZE_FIXES + 1):
        write_files(project, code_)
        problems = add_packages(project, code_["dependencies"], cfg, logf)
        if not problems:
            code, out = run([flutter_bin(cfg), "pub", "get"], cfg, cwd=project, timeout=900, log_file=logf)
            problems = "" if code == 0 else error_lines(out, 20)
        if not problems:
            say("Checking the code…")
            code, out = run([flutter_bin(cfg), "analyze", "--no-fatal-infos", "--no-fatal-warnings"], cfg, cwd=project,
                            timeout=900, log_file=logf)
            errs = [ln for ln in out.splitlines() if re.search(r"^\s*error\b", ln)]
            problems = "\n".join(errs[:40]) if errs else ""
        if not problems:
            break
        if attempt == MAX_ANALYZE_FIXES:
            note = "the code still had errors after several repairs:\n" + problems[:600]
            return {"ok": False, "apk": "", "project": str(project), "rounds": rounds, "note": note, "log": str(logf)}
        rounds += 1
        say(f"Fixing {len(problems.splitlines())} problem(s) in the code (round {rounds})…")
        code_ = repair("flutter analyze", problems)

    # build (slow) and repair
    for attempt in range(MAX_BUILD_FIXES + 1):
        say("Building the Android app (this is the slow part: 5-25 minutes)…")
        code, out = run([flutter_bin(cfg), "build", "apk", "--release"], cfg, cwd=project, timeout=3 * 3600, log_file=logf)
        apk = project / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk"
        if code == 0 and apk.is_file():
            dest_dir = desktop or _desktop()
            dest = dest_dir / f"{pkg}.apk"
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy(apk, dest)
            except OSError:
                dest = apk
            return _with_cloud({"ok": True, "apk": str(dest), "project": str(project), "rounds": rounds, "log": str(logf),
                                "note": f"built in {(time.time() - t0) / 60:.0f} minutes",
                                "mb": round(dest.stat().st_size / 1e6, 1)}, project, pkg, desktop, say, ios)
        problems = error_lines(out, 40)
        if attempt == MAX_BUILD_FIXES:
            return _with_cloud({"ok": False, "apk": "", "project": str(project), "rounds": rounds, "log": str(logf),
                                "note": "the build kept failing:\n" + problems[:600]}, project, pkg, desktop, say, ios)
        rounds += 1
        say(f"The build failed; repairing (round {rounds})…")
        code_ = repair("flutter build apk", problems)
        write_files(project, code_)
        extra = add_packages(project, code_["dependencies"], cfg, logf)
        if extra:
            log.warning("package problem during build repair: %s", extra)
    return {"ok": False, "apk": "", "project": str(project), "rounds": rounds, "note": "gave up", "log": str(logf)}


def _desktop() -> Path:
    try:
        from jarvis.skills.blog import desktop_dir
        return desktop_dir()
    except Exception:
        return Path.home() / "Desktop"


# ---- background jobs (so a 20-minute build doesn't freeze the conversation) ---------------------------

JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def start_job(name: str, description: str, router, cfg: dict, notify: Callable[[str], None]) -> dict:
    """Start a build in the background. Only one at a time (a build uses the whole laptop)."""
    with _LOCK:
        running = next((j for j in JOBS.values() if j["status"] == "running"), None)
        if running:
            raise AppBuildError(f"I'm already building '{running['name']}' ({running['stage']}); one build at a time")
        job = {"name": name, "status": "running", "stage": "starting", "started": time.time(), "result": None}
        JOBS[package_name(name)] = job

    def work() -> None:
        def say(msg: str) -> None:
            job["stage"] = msg
        try:
            if not ready(cfg):   # install the toolkit first, then build: nobody needs to be at the computer
                say("installing the app-building tools first (one time, 5-8 GB)")
                notify(f"📱 Installing the app-building tools first (one time, 5-8 GB, roughly 30-90 minutes), then "
                       f"I'll build '{name}'.")
                setup(cfg, say=say)
            res = build_app(name, description, router, cfg, say=say)
            job["result"], job["status"] = res, "done" if res["ok"] else "failed"
            ios_line = ("\n" + res["ios_note"]) if res.get("ios_note") else ""
            if res["ok"]:
                notify(f"📱 Your app '{name}' is built.\nAndroid: {res['apk']} ({res['note']}). Copy it to your Android "
                       "phone and open it to install (allow 'install unknown apps' when asked)." + ios_line)
            else:
                notify(f"📱 I couldn't finish building '{name}': {res['note']}\nThe project is in {res['project']} "
                       f"and the full log is {res['log']}. A stronger coding tool (Claude Code) can finish it from there."
                       + ios_line)
        except Exception as e:
            job["status"], job["result"] = "failed", {"ok": False, "note": str(e)}
            notify(f"📱 The build of '{name}' stopped: {e}")

    threading.Thread(target=work, daemon=True, name="app-build").start()
    return job


def job_status() -> str:
    if not JOBS:
        return "No app has been built in this session."
    rows = []
    for j in JOBS.values():
        mins = (time.time() - j["started"]) / 60
        if j["status"] == "running":
            rows.append(f"'{j['name']}': building for {mins:.0f} min — {j['stage']}")
        elif j["status"] == "done":
            rows.append(f"'{j['name']}': built — {j['result']['apk']}")
        else:
            rows.append(f"'{j['name']}': failed — {str((j['result'] or {}).get('note', ''))[:300]}")
    return "\n".join(rows)
