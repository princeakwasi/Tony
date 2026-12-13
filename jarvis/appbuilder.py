"""Tony builds Android apps himself.

  jarvis app-setup            one-time: installs Flutter, Java (if missing) and the Android SDK command-line tools
  build_android_app (skill)   description -> Flutter project -> AI-written Dart code -> check -> build -> fix -> APK

How a build goes (a fixed harness; the AI only writes and repairs Dart code):
  1. `flutter create` makes a standard, known-good Android project (the AI never writes Gradle/manifest boilerplate).
  2. The model writes the Dart files under lib/ and the pub packages it needs, as plain-text file blocks (codegen:
     a cut-off answer is continued, an unusable one goes to another model, then a smaller one-file version is asked
     for; when no model can write it, start_job tries again by itself later). Packages are added with
     `flutter pub add`, so versions always resolve.
  3. `flutter analyze` (seconds) finds code errors; the model returns just the files it changes, a few rounds at most.
  4. `flutter build apk` (minutes). A failure is DIAGNOSED from Gradle's "What went wrong" block: build-environment
     problems get their known fix (memory limit, Java 17, SDK levels, licences, locks, caches, downloads, lint, an
     outdated package) and the build runs again; Dart errors go back to the model; anything else goes to the model
     with the Android build files it may edit (a short allowed list). No outside tool is needed.
  5. The APK is copied to the Desktop and Tony says so. If he can't get it to build, he says why and what he tried.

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

from jarvis import codegen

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

def own_jdk(cfg: dict) -> Path:
    return tools_dir(cfg) / "jdk"


def install_jdk17(cfg: dict, say: Callable[[str], None] = print) -> Path:
    """Tony's own Java 17 (the version Flutter's Android builds are made for), in the tools folder."""
    t = tools_dir(cfg)
    system = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(platform.system(), "linux")
    say("Downloading Java 17 (about 190 MB)...")
    arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    url = f"https://api.adoptium.net/v3/binary/latest/17/ga/{system}/{arch}/jdk/hotspot/normal/eclipse"
    archive = t / ("jdk.zip" if WIN else "jdk.tar.gz")
    t.mkdir(parents=True, exist_ok=True)
    download(url, archive, say)
    tmp = t / "jdk-unpack"
    shutil.rmtree(tmp, ignore_errors=True)
    _extract(archive, tmp)
    inner = next((p for p in tmp.iterdir() if p.is_dir()), None)
    if inner is None:
        raise AppBuildError("the Java download didn't unpack properly; run this again")
    if system == "mac" and (inner / "Contents" / "Home").is_dir():
        inner = inner / "Contents" / "Home"
    shutil.rmtree(own_jdk(cfg), ignore_errors=True)
    shutil.move(str(inner), str(own_jdk(cfg)))
    shutil.rmtree(tmp, ignore_errors=True)
    archive.unlink(missing_ok=True)
    return own_jdk(cfg)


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
        install_jdk17(cfg, say)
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
    jh = java_home(cfg)
    if jh:   # Flutter prefers Android Studio's Java over JAVA_HOME: pin the one we checked
        run([flutter_bin(cfg), "config", "--jdk-dir", str(jh)], cfg, timeout=300)
    say(f"Done. Tony can now build Android apps (tools are in {t}).")
    return True


# ---- the AI's part: write and repair Dart code -----------------------------------------------------

DEPS_HEADER = "DEPENDENCIES: <pub packages you import besides flutter, comma-separated, or: none>\n"

WRITE_PROMPT = """You are writing a complete Flutter app (Android) in Dart. It will be compiled exactly as you write it.

The app: {description}

Rules:
- lib/main.dart must exist and contain main() and a MaterialApp. Use Material 3, clean simple screens.
- Complete, working code: no TODOs, no placeholders, no "..." and no pseudo-code. Null-safe modern Dart.
- Keep it small and solid: prefer zero or few packages. Only well-known pub.dev packages (e.g. shared_preferences,
  http, url_launcher, image_picker, share_plus, path_provider, intl). Don't use packages needing API keys or paid
  services, and don't invent package names.
- No platform (Kotlin/Swift) code, no native channels, no Firebase. Dart files under lib/ only.
- Store data on the device (shared_preferences) if the app needs to remember things.

""" + codegen.FORMAT.format(header=DEPS_HEADER)

# asked when no model managed the full app (too long for one answer, or broken): a smaller app is better than none
SMALLER = """

This time keep it SMALL: ONE file, lib/main.dart, under about 400 lines. Build the core features first and leave
extras out (they can be added later)."""

FIX_PROMPT = """This Flutter app does not compile. Fix it.

The app: {description}

Current files:
{files}

Errors from `{stage}`:
{errors}

Return ONLY the files you change, each one complete from its first line to its last (never part of a file), and the
DEPENDENCIES line listing ALL pub packages the app imports after your fix. To remove a file, write a line
=== DELETE FILE: lib/the_file.dart ===
Fix the reported errors properly (don't delete features to hide them). If a package is the problem, replace it with
plain Flutter code or a well-known package.{avoid}

""" + codegen.FORMAT.format(header=DEPS_HEADER)


class CodeNotWritten(AppBuildError):
    """None of the AI models produced usable code just now (busy, over their limits, or broken answers). Usually
    passes: start_job tries again by itself later."""


_NOT_DEPS = ("flutter", "flutter_test", "cupertino_icons")


def _dart_path(path: str) -> str:
    p = str(path).strip().replace("\\", "/").lstrip("/")
    return p if p.startswith("lib/") and p.endswith(".dart") and ".." not in p.split("/") else ""


def _accept_app(parsed: codegen.Parsed, base: dict | None = None) -> dict | str:
    """An answer -> {"files", "dependencies"}, or why it can't be used. With `base` (a repair), the answer's files
    replace or add to the current ones and DELETE FILE lines remove them."""
    got = {p: c for p, c in ((_dart_path(k), v) for k, v in parsed.files.items()) if p and isinstance(c, str)}
    gone = [p for p in (_dart_path(x) for x in parsed.deleted) if p and p != "lib/main.dart"]
    if not got and not gone:
        return "no Dart files under lib/ in the answer"
    files = dict(base["files"]) if base else {}
    files.update(got)
    for p in gone:
        files.pop(p, None)
    if not str(files.get("lib/main.dart", "")).strip():
        return "no lib/main.dart in the answer"
    raw = parsed.meta.get("dependencies")
    if not isinstance(raw, list):
        raw = list((base or {}).get("dependencies") or [])
    deps = [str(x).strip() for x in raw if re.fullmatch(r"[a-z0-9_]{2,40}", str(x).strip())]
    return {"files": files, "dependencies": [x for x in dict.fromkeys(deps) if x not in _NOT_DEPS]}


def parse_code(text: str) -> dict | None:
    got = _accept_app(codegen.parse(text or "", default_path="lib/main.dart"))
    return None if isinstance(got, str) else got


def ask_code(router, prompt: str, base: dict | None = None, fallback: str = "",
             say: Callable[[str], None] | None = None) -> dict:
    """The AI's code for `prompt` (whole app, or with `base` the changed files merged into it). Different models in
    turn, then `fallback`; raises CodeNotWritten when none of them gave usable code."""
    one_file = not base or list(base["files"]) == ["lib/main.dart"]
    try:
        return codegen.ask(router, prompt, lambda p: _accept_app(p, base), fallback=fallback, say=say,
                           default_path="lib/main.dart" if one_file else "")
    except codegen.CodegenError as e:
        raise CodeNotWritten(f"my AI couldn't write the code ({e})") from None


def error_lines(output: str, limit: int = 60) -> str:
    """The lines of a tool's output that say what is wrong."""
    lines = (output or "").splitlines()
    keep = [ln.rstrip() for ln in lines if re.search(
        r"error[ :•-]|Error:|lib[/\\].*\.dart|FAILURE|What went wrong|Could not|cannot|isn't defined|not found|"
        r"Because .* depends on|version solving failed|Exception", ln)]
    keep = [k for k in dict.fromkeys(keep) if k.strip()]
    return "\n".join(keep[:limit]) or "\n".join(lines[-40:])


# ---- reading a failed build ---------------------------------------------------------------------

def failure_text(output: str, limit: int = 45) -> str:
    """What actually went wrong: Gradle's whole "What went wrong" block(s), Dart/Kotlin error lines, and Flutter's own
    error lines. (Keeping only the line that SAYS "What went wrong" hid the reason from everyone.)"""
    lines = (output or "").splitlines()
    picked: list[str] = []
    i = 0
    while i < len(lines):
        if re.match(r"\s*\*\s*What went wrong", lines[i]):
            j = i + 1
            while j < len(lines) and not re.match(r"\s*\*\s*(Try|Get more help|Exception is)\b", lines[j]):
                if lines[j].strip():
                    picked.append(lines[j].rstrip())
                j += 1
            i = j
            continue
        ln = lines[i]
        if re.search(r"(lib[/\\][^\s:]+\.dart:\d+:\d+: ?Error)|^\s*e: |^\s*Error: |\berror: |\[!\]|^ERROR:|"
                     r"Because .* depends on|version solving failed|No space left|not enough space", ln):
            picked.append(ln.rstrip())
        i += 1
    picked = [p for p in dict.fromkeys(picked) if p.strip()]
    return "\n".join(picked[:limit]) or error_lines(output, limit)


_KINDS = [   # (kind, pattern): checked in this order
    ("disk", r"No space left on device|not enough space on the disk|There is not enough space"),
    ("dart", r"lib[/\\][^\s:]+\.dart:\d+:\d+: ?Error|compileFlutterBuildRelease|Dart compiler exited"),
    ("memory", r"OutOfMemoryError|Java heap space|Metaspace|GC overhead limit|daemon disappeared|daemon has terminated|"
               r"Could not reserve enough space|insufficient memory|paging file is too small|Native memory allocation"),
    ("java", r"Unsupported class file major version|incompatible with Java|requires Java \d+|Java \d+ (is|or higher)|"
             r"Inconsistent JVM-target|JVM target compatibility|compiled by a more recent version of the Java|"
             r"Could not open cp_settings|BUG! exception in phase|Unsupported Java|invalid source release"),
    ("license", r"licen[cs]es? (for|have) .{0,80}not (been )?accepted|You have not accepted the licen"),
    ("lock", r"Timeout waiting to lock|currently in use by another Gradle|Gradle could not start your build|"
             r"Could not create service of type|it is currently in use"),
    ("cache", r"Could not read workspace metadata|zip END header not found|error in opening zip file|invalid (LOC|CEN) "
              r"header|Corrupt(ed)? |is not a valid zip|Could not read .{0,60}\.bin|Unable to delete directory|"
              r"Failed to transform|Could not isolate"),
    ("sdk", r"minSdkVersion \d+ cannot be smaller than version \d+|requires a higher minSdkVersion|"
            r"compile against version \d+|compileSdk(Version)? (of )?\d+ or (later|higher)|minCompileSdk|"
            r"requires Android NDK|NDK version|ndkVersion|requires compileSdk"),
    ("plugin", r"Namespace not specified|package attribute .{0,40}is (no longer|not) supported|"
               r"A problem occurred (configuring|evaluating) project ':(?!app\b)[\w-]+'|"
               r"Execution failed for task ':(?!app:)[\w-]+:"),
    ("lint", r"lintVital\w*Release|Lint found fatal errors"),
    ("network", r"Could not (resolve|download|GET|HEAD|get resource)|Read timed out|Connect(ion)? timed out|"
                r"Connection (reset|refused)|Remote host terminated|Unknown host|No such host|handshake|PKIX|"
                r"unable to find valid certification|Network is unreachable|Failed to download|SocketException"),
]


def diagnose(output: str) -> dict:
    """-> {"kind", "text", ...details}. kind: disk, dart, memory, java, license, lock, cache, sdk, plugin, lint,
    network or unknown."""
    text = failure_text(output)
    hay = (output or "")[-60000:]
    for kind, pat in _KINDS:
        if re.search(pat, hay, re.I):
            d = {"kind": kind, "text": text}
            if kind == "sdk":
                mins = [int(x) for x in re.findall(r"cannot be smaller than version (\d+)|minSdkVersion (?:of )?(\d+)",
                                                   hay) for x in x if x]
                comps = [int(x) for x in re.findall(r"compile against version (\d+)|compileSdk(?:Version)? (?:of )?(\d+)"
                                                    r"|minCompileSdk[^\d]{0,20}(\d+)", hay) for x in x if x]
                ndk = re.findall(r"(\d{2}\.\d+\.\d{4,})", hay)
                d.update(min_sdk=max(mins) if mins else None, compile_sdk=max(comps) if comps else None,
                         ndk=max(ndk, key=lambda v: [int(p) for p in v.split(".")]) if ndk else None)
            if kind == "plugin":
                m = re.search(r"project ':([\w-]+)'|task ':([\w-]+):", hay)
                d["package"] = (m.group(1) or m.group(2)) if m else None
            return d
    return {"kind": "unknown", "text": text}


# ---- fixing the build environment (no AI needed) -----------------------------------------------------

def _app_gradle(project: Path) -> Path | None:
    for name in ("build.gradle.kts", "build.gradle"):
        p = project / "android" / "app" / name
        if p.is_file():
            return p
    return None


def _set_android_value(text: str, key: str, value: str, kts: bool) -> str:
    """Set minSdk / compileSdk / ndkVersion in the app's android { } block (Groovy or Kotlin script)."""
    names = {"minSdk": r"minSdk(?:Version)?", "compileSdk": r"compileSdk(?:Version)?", "ndkVersion": r"ndkVersion"}[key]
    line = f"{key} = {value}" if kts else f"{key} {value}"
    pat = re.compile(rf"^(\s*){names}\b\s*=?\s*[^\n]*$", re.M)
    if pat.search(text):
        return pat.sub(lambda m: m.group(1) + line, text, count=1)
    return re.sub(r"(android\s*\{\s*\n)", lambda m: m.group(1) + f"    {line}\n", text, count=1)


def set_sdk_levels(project: Path, min_sdk: int | None = None, compile_sdk: int | None = None,
                   ndk: str | None = None) -> list[str]:
    f = _app_gradle(project)
    if f is None:
        return []
    kts, text, done = f.suffix == ".kts", f.read_text(encoding="utf-8"), []
    if min_sdk:
        text = _set_android_value(text, "minSdk", str(min_sdk), kts)
        done.append(f"minSdk {min_sdk}")
    if compile_sdk:
        text = _set_android_value(text, "compileSdk", str(compile_sdk), kts)
        done.append(f"compileSdk {compile_sdk}")
    if ndk:
        text = _set_android_value(text, "ndkVersion", f'"{ndk}"', kts)
        done.append(f"NDK {ndk}")
    f.write_text(text, encoding="utf-8")
    return done


def disable_release_lint(project: Path) -> bool:
    f = _app_gradle(project)
    if f is None:
        return False
    text = f.read_text(encoding="utf-8")
    if "checkReleaseBuilds" in text:
        return False
    block = ("    lint {\n        checkReleaseBuilds = false\n        abortOnError = false\n    }\n" if f.suffix == ".kts"
             else "    lint {\n        checkReleaseBuilds false\n        abortOnError false\n    }\n")
    new = re.sub(r"(android\s*\{\s*\n)", lambda m: m.group(1) + block, text, count=1)
    f.write_text(new, encoding="utf-8")
    return new != text


def gradle_memory_gb(ram: int | None = None) -> int:
    """How much memory Gradle may take on this computer (Flutter's template asks for 8 GB: too much on 12 GB with
    Tony, the browser and maybe a local AI model running too)."""
    if ram is None:
        try:
            from jarvis.llm.client import ram_bytes
            ram = ram_bytes()
        except Exception:
            ram = 0
    gb = ram / 2**30 if ram else 8
    return 2 if gb < 10 else 3 if gb < 20 else 4


def fit_gradle_memory(project: Path, gb: int | None = None, low: bool = False) -> bool:
    """Cap Gradle's memory in android/gradle.properties (low=True after it ran out: smaller, no daemon, 1 worker)."""
    f = project / "android" / "gradle.properties"
    if not f.parent.is_dir():
        return False
    try:
        text = f.read_text(encoding="utf-8") if f.is_file() else ""
    except OSError:
        return False
    gb = gb or gradle_memory_gb()
    if low:
        gb = max(1, gb - 1)
    want = {"org.gradle.jvmargs": f"-Xmx{gb}g -XX:MaxMetaspaceSize=768m -XX:+HeapDumpOnOutOfMemoryError "
                                  "-Dfile.encoding=UTF-8",
            "kotlin.daemon.jvmargs": "-Xmx1g"}
    if low:
        want.update({"org.gradle.daemon": "false", "org.gradle.workers.max": "1", "org.gradle.parallel": "false"})
    cur = re.search(r"^org\.gradle\.jvmargs=.*-Xmx(\d+)([gGmM])", text, re.M)
    if cur and not low:
        have_gb = int(cur.group(1)) / (1024 if cur.group(2).lower() == "m" else 1)
        if have_gb <= gb:
            want.pop("org.gradle.jvmargs")          # already modest: leave it
    new = text
    for k, v in want.items():
        pat = re.compile(rf"^{re.escape(k)}=.*$", re.M)
        new = pat.sub(f"{k}={v}", new) if pat.search(new) else new.rstrip("\n") + f"\n{k}={v}\n"
    if new != text:
        try:
            f.write_text(new.lstrip("\n"), encoding="utf-8")
        except OSError:
            return False
        return True
    return False


def stop_gradle(project: Path, cfg: dict, logf: Path) -> None:
    gw = project / "android" / ("gradlew.bat" if WIN else "gradlew")
    if gw.is_file():
        run([gw, "--stop"], cfg, cwd=project / "android", timeout=120, log_file=logf)


def clean_caches(project: Path, cfg: dict, logf: Path) -> None:
    run([flutter_bin(cfg), "clean"], cfg, cwd=project, timeout=600, log_file=logf)
    caches = tools_dir(cfg) / "gradle" / "caches"
    for d in list(caches.glob("transforms-*")) + list(caches.glob("*/transforms")) + list(caches.glob("journal-*")):
        shutil.rmtree(d, ignore_errors=True)


def use_jdk17(cfg: dict, say: Callable[[str], None], logf: Path) -> bool:
    if not (own_jdk(cfg) / "bin" / ("java.exe" if WIN else "java")).is_file():
        install_jdk17(cfg, say)
    code, _ = run([flutter_bin(cfg), "config", "--jdk-dir", str(own_jdk(cfg))], cfg, timeout=300, log_file=logf)
    return code == 0


ANDROID_EDITABLE = ("android/app/build.gradle", "android/app/build.gradle.kts", "android/build.gradle",
                    "android/build.gradle.kts", "android/settings.gradle", "android/settings.gradle.kts",
                    "android/gradle.properties", "android/gradle/wrapper/gradle-wrapper.properties",
                    "android/app/src/main/AndroidManifest.xml")

FIX_ANDROID_PROMPT = """This Flutter app's Android build fails, and it isn't the Dart code. Fix the Android build
configuration.

The app: {description}
Packages it uses: {deps}

Errors from `flutter build apk`:
{errors}

The current Android build files:
{files}

Return only the files from the list above that you change, each one complete. Only change what the errors need
(versions, SDK levels, settings). Keep the Flutter plugin lines as they are. Don't add signing keys, repositories
you're not sure exist, or anything that downloads scripts.

""" + codegen.FORMAT.format(header="REMOVE_PACKAGES: <pub packages to drop because they can't build, "
                                   "comma-separated, or: none>\n")


def ask_android_fix(router, project: Path, description: str, deps: list[str], errors: str) -> dict:
    files = {}
    for rel in ANDROID_EDITABLE:
        p = project / rel
        if p.is_file():
            files[rel] = p.read_text(encoding="utf-8", errors="replace")
    prompt = FIX_ANDROID_PROMPT.format(description=description[:1500], deps=", ".join(deps) or "none",
                                       errors=errors[:5000], files=codegen.files_block(files, limit=20000, first=errors))

    def accept(parsed: codegen.Parsed) -> dict | str:
        out = {}
        for k, v in parsed.files.items():
            rel = str(k).strip().replace("\\", "/").lstrip("/")
            if rel in ANDROID_EDITABLE and isinstance(v, str) and v.strip():
                out[rel] = v
        drop = [x for x in (parsed.meta.get("remove_packages") or []) if re.fullmatch(r"[a-z0-9_]{2,40}", str(x))]
        return {"files": out, "remove": drop} if out or drop else "no change to the Android build files"

    try:
        return codegen.ask(router, prompt, accept, attempts=2, temperature=0.1)
    except codegen.CodegenError as e:
        log.info("no Android build fix from the AI: %s", e)
        return {"files": {}, "remove": []}


# ---- one build, start to finish -----------------------------------------------------------------

def package_name(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    s = s or "tony_app"
    return ("app_" + s if s[0].isdigit() else s)[:40]


META = ".tony_app.json"


def previous_description(cfg: dict, name: str) -> str:
    """What an earlier build of this app was asked to make (to carry on with 'build PureStatus again')."""
    pkg = package_name(name)
    project = apps_dir(cfg) / pkg
    try:
        return json.loads((project / META).read_text(encoding="utf-8")).get("description", "")
    except (OSError, ValueError):
        pass
    try:                                       # older builds: the log starts with the description
        head = (apps_dir(cfg) / f"{pkg}.build.log").read_text(encoding="utf-8", errors="replace").split("\n$ ", 1)[0]
        return "\n".join(head.splitlines()[1:]).strip()
    except OSError:
        return ""


def _read_meta(project: Path) -> dict:
    try:
        d = json.loads((project / META).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def code_is_mine(project: Path) -> bool:
    """Is lib/ code Tony wrote (not `flutter create`'s counter demo, left when writing the code failed)?"""
    meta = _read_meta(project)
    if "written" in meta:
        return bool(meta["written"])
    try:                                       # projects from before the flag: the demo has a telltale counter
        return "_incrementCounter" not in (project / "lib" / "main.dart").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def existing_code(project: Path) -> dict | None:
    """The app's current Dart files and packages, if it was written before."""
    lib = project / "lib"
    if not (lib / "main.dart").is_file() or not code_is_mine(project):
        return None
    files = {str(p.relative_to(project)).replace("\\", "/"): p.read_text(encoding="utf-8", errors="replace")
             for p in lib.rglob("*.dart")}
    deps = []
    try:
        spec = (project / "pubspec.yaml").read_text(encoding="utf-8")
        block = re.search(r"^dependencies:\s*\n((?:[ \t]+.*\n?)*)", spec, re.M)
        if block:
            deps = [m for m in re.findall(r"^  ([a-z0-9_]+):", block.group(1), re.M)
                    if m not in ("flutter", "cupertino_icons")]
    except OSError:
        pass
    return {"files": files, "dependencies": deps}


def write_files(project: Path, code: dict) -> None:
    lib = project / "lib"
    for old in lib.rglob("*.dart"):          # `code` holds every file (repairs are merged in): stale ones must go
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


_sleep = time.sleep          # tests make waiting instant
MAX_BUILDS = 7               # full `flutter build apk` runs per request (each 5-25 minutes)


def build_app(name: str, description: str, router, cfg: dict, say: Callable[[str], None] = print,
              desktop: Path | None = None, ios: bool = True) -> dict:
    """Description -> installable APK. Returns {"ok", "apk", "project", "rounds", "note", "tried"}; raises
    AppBuildError when the tools aren't installed or the AI can't produce code at all."""
    if not ready(cfg):
        raise AppBuildError("the app-building tools aren't installed yet (missing: " + ", ".join(missing(cfg))
                            + "). Install them once with:  jarvis app-setup")
    pkg = package_name(name)
    root = apps_dir(cfg)
    if " " in str(root):
        raise AppBuildError(f"the apps folder '{root}' has a space in its path; set another with: jarvis set appbuilder.apps_dir C:/TonyApps")
    project = root / pkg
    root.mkdir(parents=True, exist_ok=True)
    before = previous_description(cfg, name)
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
    same = bool(before) and before.strip() == description.strip()
    code_ = existing_code(project) if same else None

    def mark(written: bool) -> None:
        try:
            (project / META).write_text(json.dumps({"name": name, "description": description, "written": written}),
                                        encoding="utf-8")
        except OSError:
            pass

    mark(bool(code_))
    if code_:
        say("Carrying on with the code I wrote last time…")
    else:
        say("Writing the code…")
        whole = WRITE_PROMPT.format(description=description)
        code_ = ask_code(router, whole, fallback=whole + SMALLER, say=say)
        write_files(project, code_)
        mark(True)
    rounds, note, banned = 0, "", set()

    def repair(stage: str, errors: str) -> dict:
        avoid = (f"\nDon't use these packages (they don't build here): {', '.join(sorted(banned))}." if banned else "")
        fixed = ask_code(router, FIX_PROMPT.format(description=description, files=codegen.files_block(
            code_["files"], first=errors), stage=stage, errors=errors[:5000], avoid=avoid), base=code_, say=say)
        fixed["dependencies"] = [d for d in fixed["dependencies"] if d not in banned]
        return fixed

    # check (fast) and repair
    for attempt in range(MAX_ANALYZE_FIXES + 1):
        write_files(project, code_)
        problems = add_packages(project, code_["dependencies"], cfg, logf)
        if not problems:
            code, out = run([flutter_bin(cfg), "pub", "get"], cfg, cwd=project, timeout=900, log_file=logf)
            problems = "" if code == 0 else failure_text(out, 20)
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
            return {"ok": False, "apk": "", "project": str(project), "rounds": rounds, "note": note, "log": str(logf),
                    "tried": []}
        rounds += 1
        say(f"Fixing {len(problems.splitlines())} problem(s) in the code (round {rounds})…")
        code_ = repair("flutter analyze", problems)

    # build (slow): diagnose each failure and fix its real cause
    if fit_gradle_memory(project):
        log.info("capped Gradle's memory for this computer")
    tried: list[str] = []
    done: set[str] = set()
    counts: dict[str, int] = {}
    diag: dict = {"kind": "unknown", "text": ""}
    for attempt in range(MAX_BUILDS):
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
            extra = f" (on the way I {'; '.join(tried)})" if tried else ""
            return _with_cloud({"ok": True, "apk": str(dest), "project": str(project), "rounds": rounds, "log": str(logf),
                                "note": f"built in {(time.time() - t0) / 60:.0f} minutes{extra}", "tried": tried,
                                "mb": round(dest.stat().st_size / 1e6, 1)}, project, pkg, desktop, say, ios)
        diag = diagnose(out)
        kind = diag["kind"]
        counts[kind] = counts.get(kind, 0) + 1
        log.info("app build failed (%s): %s", kind, diag["text"][:300])
        if kind == "disk":
            return _with_cloud({"ok": False, "apk": "", "project": str(project), "rounds": rounds, "log": str(logf),
                                "tried": tried, "note": "the computer's disk is full, so the build can't finish. Free "
                                "at least 5 GB on the C: drive (empty the Recycle Bin, Disk Clean-up, delete big "
                                "downloads), then tell me to build it again; I'll carry on from here."},
                               project, pkg, desktop, say, ios)
        fixed = fix_environment(diag, project, cfg, logf, say, done, counts)
        if fixed is None and kind == "plugin" and diag.get("package") in code_["dependencies"] \
                and diag["package"] not in banned:
            banned.add(diag["package"])
            run([flutter_bin(cfg), "pub", "remove", diag["package"]], cfg, cwd=project, timeout=600, log_file=logf)
            code_ = repair("flutter build apk", f"The package '{diag['package']}' can't be built with this Android "
                                                f"setup. Rewrite without it.\n{diag['text']}")
            write_files(project, code_)
            add_packages(project, code_["dependencies"], cfg, logf)
            fixed = f"replaced the package '{diag['package']}', which doesn't build any more"
        if fixed is None and kind == "dart" and counts["dart"] <= MAX_BUILD_FIXES:
            code_ = repair("flutter build apk", diag["text"])
            write_files(project, code_)
            add_packages(project, code_["dependencies"], cfg, logf)
            fixed = "fixed errors in the app's code"
        if fixed is None and counts.get("android-ai", 0) < 2:
            counts["android-ai"] = counts.get("android-ai", 0) + 1
            got = ask_android_fix(router, project, description, code_["dependencies"], diag["text"])
            for rel, content in got["files"].items():
                (project / rel).write_text(content, encoding="utf-8")
            removed = [d for d in got["remove"] if d in code_["dependencies"] and d not in banned]
            for d in removed:
                banned.add(d)
                run([flutter_bin(cfg), "pub", "remove", d], cfg, cwd=project, timeout=600, log_file=logf)
            if removed:
                code_ = repair("flutter build apk", f"These packages were removed: {', '.join(removed)}. Rewrite "
                                                    f"without them.\n{diag['text']}")
                write_files(project, code_)
                add_packages(project, code_["dependencies"], cfg, logf)
            if got["files"] or removed:
                fixed = ("adjusted the Android build settings (" + ", ".join(sorted(got["files"])) + ")"
                         if got["files"] else f"dropped {', '.join(removed)}")
        if fixed is None:
            break
        rounds += 1
        tried.append(fixed)
        say(f"The build failed ({kind}); I {fixed}. Building again…")
    what = diag["text"].strip()[:700] or "(no error text)"
    note = (f"the build kept failing. What went wrong:\n{what}\nWhat I tried: "
            + ("; ".join(tried) if tried else "nothing I know fixes this one") + ".")
    return _with_cloud({"ok": False, "apk": "", "project": str(project), "rounds": rounds, "log": str(logf),
                        "note": note, "tried": tried, "kind": diag["kind"]}, project, pkg, desktop, say, ios)


def fix_environment(diag: dict, project: Path, cfg: dict, logf: Path, say: Callable[[str], None], done: set[str],
                    counts: dict[str, int]) -> str | None:
    """The known fix for a build-environment failure, applied. -> what was done in words, or None (no known fix
    left for it)."""
    kind = diag["kind"]
    if kind == "memory" and "memory" not in done:
        done.add("memory")
        stop_gradle(project, cfg, logf)
        fit_gradle_memory(project, low=True)
        return "gave the build less memory to work with (this laptop ran out)"
    if kind == "java" and "java" not in done:
        done.add("java")
        stop_gradle(project, cfg, logf)
        use_jdk17(cfg, say, logf)
        return "switched the build to Java 17 (the Java on this computer didn't match)"
    if kind == "license" and "license" not in done:
        done.add("license")
        run([sdkmanager_bin(cfg), f"--sdk_root={sdk_dir(cfg)}", "--licenses"], cfg, input_text="y\n" * 80,
            timeout=900, log_file=logf)
        return "accepted the Android licences"
    if kind == "lock" and counts.get("lock", 0) <= 2:
        stop_gradle(project, cfg, logf)
        _sleep(20)
        return "stopped a stuck earlier build that was holding its files"
    if kind == "cache" and "cache" not in done:
        done.add("cache")
        stop_gradle(project, cfg, logf)
        clean_caches(project, cfg, logf)
        return "cleared damaged build caches"
    if kind == "sdk":
        key = f"sdk:{diag.get('min_sdk')}:{diag.get('compile_sdk')}:{diag.get('ndk')}"
        if key not in done and (diag.get("min_sdk") or diag.get("compile_sdk") or diag.get("ndk")):
            done.add(key)
            what = set_sdk_levels(project, diag.get("min_sdk"), diag.get("compile_sdk"), diag.get("ndk"))
            if what:
                return "raised the Android version settings a package needs (" + ", ".join(what) + ")"
    if kind == "lint" and "lint" not in done:
        done.add("lint")
        if disable_release_lint(project):
            return "turned off the release lint check that was blocking the build"
    if kind == "network" and counts.get("network", 0) <= 3:
        _sleep(60 * counts["network"])
        return "waited and tried again (downloads from Google/Maven failed)"
    return None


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
            res = codegen.retrying(lambda: build_app(name, description, router, cfg, say=say), CodeNotWritten,
                                   name, say, notify, "📱")
            job["result"], job["status"] = res, "done" if res["ok"] else "failed"
            ios_line = ("\n" + res["ios_note"]) if res.get("ios_note") else ""
            if res["ok"]:
                notify(f"📱 Your app '{name}' is built.\nAndroid: {res['apk']} ({res['note']}). Copy it to your Android "
                       "phone and open it to install (allow 'install unknown apps' when asked)." + ios_line)
            else:
                notify(f"📱 I couldn't finish building '{name}': {res['note']}\nThe project is in {res['project']} "
                       f"and the full log is {res['log']}. Say 'build {name} again' and I'll carry on from there."
                       + ios_line)
        except CodeNotWritten as e:
            job["status"], job["result"] = "failed", {"ok": False, "note": str(e)}
            notify(codegen.gave_up_message(name, e, "📱"))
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
