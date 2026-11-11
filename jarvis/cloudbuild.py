"""iPhone (and Android) builds on GitHub's cloud computers, for when this computer can't (iPhone apps can only be
compiled on a Mac).

Tony pushes the Flutter project to a private GitHub repository of the user's, together with a build workflow. GitHub
Actions compiles it (iPhone on a macOS runner, Android on Linux), and Tony downloads the results:
  <app>.ipa   unsigned: install it on an iPhone with Sideloadly (free Apple ID; re-install every 7 days), or sign it
              with an Apple Developer account ($99/year) for TestFlight / the App Store
  <app>.apk   the Android app (a second copy, built in the cloud)

Needs GITHUB_TOKEN: a fine-grained token with Administration, Contents and Actions (read & write) on the user's
repositories, or a classic token with the `repo` and `workflow` scopes.
"""
from __future__ import annotations

import base64
import io
import os
import time
import zipfile
from pathlib import Path
from typing import Callable

import httpx

API = "https://api.github.com"
SKIP_DIRS = {"build", ".dart_tool", ".gradle", ".idea", ".git", "Pods", ".symlinks", "ephemeral", ".pub-cache",
             ".fvm", ".plugin_symlinks"}
SKIP_FILES = {".flutter-plugins", ".flutter-plugins-dependencies", "local.properties", ".packages"}
MAX_FILE = 2_000_000

WORKFLOW = """name: Tony app build
on:
  push:
  workflow_dispatch:
jobs:
  android:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-java@v4
        with: {distribution: temurin, java-version: '17'}
      - uses: subosito/flutter-action@v2
        with: {channel: stable, cache: true}
      - run: flutter pub get
      - run: flutter build apk --release
      - uses: actions/upload-artifact@v4
        with: {name: android, path: build/app/outputs/flutter-apk/app-release.apk}
  ios:
    runs-on: macos-latest
    steps:
      - uses: actions/checkout@v4
      - uses: subosito/flutter-action@v2
        with: {channel: stable, cache: true}
      - name: Add the iPhone project if it's missing
        run: test -d ios || flutter create --platforms ios .
      - run: flutter pub get
      - run: flutter build ios --release --no-codesign
      - name: Package an unsigned .ipa
        run: |
          mkdir -p Payload
          cp -R build/ios/iphoneos/Runner.app Payload/
          zip -qr app-unsigned.ipa Payload
      - uses: actions/upload-artifact@v4
        with: {name: ios, path: app-unsigned.ipa}
"""


class CloudBuildError(RuntimeError):
    pass


def token() -> str:
    return (os.environ.get("GITHUB_TOKEN") or "").strip()


def configured() -> bool:
    return bool(token())


class GitHub:
    def __init__(self, tok: str, http=None):
        self.http = http or httpx.Client(timeout=60, follow_redirects=True)
        self.h = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28"}

    def req(self, method: str, path: str, ok=(200, 201), **kw):
        r = self.http.request(method, path if path.startswith("http") else API + path, headers=self.h, **kw)
        if r.status_code not in ok:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = r.text[:200]
            hint = ""
            if r.status_code in (401, 403):
                hint = (" (the GitHub token is wrong or missing a permission: it needs Administration, Contents and "
                        "Actions read & write, or the classic 'repo' and 'workflow' scopes)")
            raise CloudBuildError(f"GitHub said {r.status_code}: {msg}{hint}")
        return r


def _project_files(project: Path) -> list[tuple[str, bytes]]:
    out = []
    for p in sorted(project.rglob("*")):
        rel = p.relative_to(project)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or rel.parts[0] in SKIP_DIRS:
            continue
        if not p.is_file() or p.name in SKIP_FILES or p.suffix in (".apk", ".ipa", ".log", ".iml"):
            continue
        data = p.read_bytes()
        if len(data) <= MAX_FILE:
            out.append((rel.as_posix(), data))
    return out


def push_project(project: Path, repo_name: str, gh: GitHub, say: Callable[[str], None] = print) -> tuple[str, str]:
    """Create (or reuse) a private repo and commit the project plus the workflow. -> (owner/repo, commit sha)."""
    owner = gh.req("GET", "/user").json()["login"]
    full = f"{owner}/{repo_name}"
    r = gh.req("GET", f"/repos/{full}", ok=(200, 404))
    if r.status_code == 404:
        say("Creating a private GitHub repository for the app…")
        gh.req("POST", "/user/repos", json={"name": repo_name, "private": True, "auto_init": True,
                                             "description": "App built by Tony"})
        for _ in range(10):        # the first commit appears a moment after creation
            if gh.req("GET", f"/repos/{full}/git/ref/heads/main", ok=(200, 404, 409)).status_code == 200:
                break
            time.sleep(2)
    branch = gh.req("GET", f"/repos/{full}").json().get("default_branch", "main")
    base = gh.req("GET", f"/repos/{full}/git/ref/heads/{branch}").json()["object"]["sha"]
    base_tree = gh.req("GET", f"/repos/{full}/git/commits/{base}").json()["tree"]["sha"]
    say("Uploading the app's code to GitHub…")
    tree = []
    files = _project_files(project) + [(".github/workflows/tony-build.yml", WORKFLOW.encode())]
    for path, data in files:
        blob = gh.req("POST", f"/repos/{full}/git/blobs",
                      json={"content": base64.b64encode(data).decode(), "encoding": "base64"}).json()["sha"]
        tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob})
    tree_sha = gh.req("POST", f"/repos/{full}/git/trees", json={"base_tree": base_tree, "tree": tree}).json()["sha"]
    commit = gh.req("POST", f"/repos/{full}/git/commits",
                    json={"message": "Build by Tony", "tree": tree_sha, "parents": [base]}).json()["sha"]
    gh.req("PATCH", f"/repos/{full}/git/refs/heads/{branch}", json={"sha": commit, "force": True})
    return full, commit


def wait_for_run(full: str, sha: str, gh: GitHub, say: Callable[[str], None] = print, timeout: float = 5400,
                 sleep=time.sleep, now=time.time) -> dict:
    start = now()
    run = None
    while now() - start < timeout:
        runs = gh.req("GET", f"/repos/{full}/actions/runs", params={"head_sha": sha}).json().get("workflow_runs", [])
        run = runs[0] if runs else None
        if run and run.get("status") == "completed":
            return run
        say(f"Building in the cloud ({(now() - start) / 60:.0f} min so far)…" if run else "Waiting for GitHub to start…")
        sleep(30)
    raise CloudBuildError("the cloud build took too long" + (f": {run.get('html_url')}" if run else ""))


def fetch_results(full: str, run: dict, dest: Path, app: str, gh: GitHub) -> dict:
    """Download the built files. -> {"ios": path or "", "android": path or "", "failed": [job names], "url": run page}"""
    out = {"ios": "", "android": "", "failed": [], "url": run.get("html_url", "")}
    jobs = gh.req("GET", f"/repos/{full}/actions/runs/{run['id']}/jobs").json().get("jobs", [])
    out["failed"] = [j["name"] for j in jobs if j.get("conclusion") not in ("success", "skipped")]
    arts = gh.req("GET", f"/repos/{full}/actions/runs/{run['id']}/artifacts").json().get("artifacts", [])
    dest.mkdir(parents=True, exist_ok=True)
    for a in arts:
        if a.get("name") not in ("ios", "android"):
            continue
        z = gh.req("GET", f"/repos/{full}/actions/artifacts/{a['id']}/zip").content
        with zipfile.ZipFile(io.BytesIO(z)) as zf:
            for member in zf.namelist():
                if member.endswith((".ipa", ".apk")):
                    target = dest / (f"{app}-iphone-unsigned.ipa" if member.endswith(".ipa") else f"{app}-cloud.apk")
                    target.write_bytes(zf.read(member))
                    out["ios" if member.endswith(".ipa") else "android"] = str(target)
    return out


def build_in_cloud(project: Path, app: str, dest: Path, say: Callable[[str], None] = print, http=None) -> dict:
    tok = token()
    if not tok:
        raise CloudBuildError("no GitHub token saved (paste one to Tony, or: jarvis secret GITHUB_TOKEN)")
    gh = GitHub(tok, http)
    full, sha = push_project(project, f"tony-app-{app.replace('_', '-')}", gh, say)
    run = wait_for_run(full, sha, gh, say)
    return fetch_results(full, run, dest, app, gh)
