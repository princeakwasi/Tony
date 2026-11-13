"""Building apps the way that works on any computer: Tony writes the project's source code into a folder (plain
text files, nothing to install), then drafts a ready-to-paste Claude Code prompt to build, test and finish it.

Tony never tries to install SDKs (Flutter, Android Studio, Xcode) or compile: those are multi-gigabyte, long-running
jobs, and iPhone apps can only be compiled on a Mac. A coding agent (Claude Code) does that part.
"""
from __future__ import annotations

import re
from pathlib import Path

from .base import SkillError
from .files import _FileSkill

BUILD = r"\b(build|make|create|develop|code|write)\b.*\b(apps?|application|apk|website|web ?site|program|game|software)\b"
MAX_FILES, MAX_BYTES = 60, 400_000


def project_dir(skill: _FileSkill, name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9 _-]+", "", name or "").strip().replace(" ", "-")[:60]
    if not safe:
        raise SkillError("give the project a short name, e.g. 'bye-bye-blur'")
    return skill.resolve(str(Path.home() / "Documents" / "Projects" / safe))


class WriteAppProject(_FileSkill):
    name = "write_app_project"
    description = ("Write the source code of an app, website or program into a new project folder (Documents/Projects/"
                   "<name>), many files in ONE call. Use this FIRST when asked to build/make/create an app: write real, "
                   "complete code (e.g. a Flutter project for Android+iPhone, or HTML/JS for a web app) plus a README. "
                   "Do NOT try to install SDKs or run builds yourself. Then call draft_claude_code_prompt so Claude "
                   "Code can build and finish it.")
    keywords = "build app application android ios iphone flutter website program code project source write create develop"
    triggers = BUILD
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "short project name, becomes the folder name"},
            "files": {"type": "array", "description": "every source file to create",
                      "items": {"type": "object", "properties": {
                          "path": {"type": "string", "description": "path inside the project, e.g. lib/main.dart"},
                          "content": {"type": "string"}}, "required": ["path", "content"]}},
        },
        "required": ["name", "files"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        files = args.get("files") or []
        return (f"create the project folder Documents/Projects/{args.get('name')} with {len(files)} file(s): "
                + ", ".join(str(f.get("path")) for f in files[:8]) + ("…" if len(files) > 8 else ""))

    def run(self, name: str, files: list) -> str:
        root = project_dir(self, name)
        if not files:
            raise SkillError("no files given: pass the project's source files")
        if len(files) > MAX_FILES:
            raise SkillError(f"too many files in one call (max {MAX_FILES}); write the core files first")
        if sum(len(str(f.get("content", ""))) for f in files) > MAX_BYTES:
            raise SkillError("that's too much code for one call; write the core files first, then add the rest")
        written = []
        for f in files:
            rel = str(f.get("path", "")).replace("\\", "/").lstrip("/")
            if not rel or ".." in rel.split("/"):
                raise SkillError(f"bad file path '{f.get('path')}': use paths inside the project, like lib/main.dart")
            target = self.resolve(str(root / rel))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(f.get("content", "")), encoding="utf-8")
            written.append(rel)
        return (f"Wrote {len(written)} file(s) to {root}:\n" + "\n".join(f"- {w}" for w in written)
                + "\nThe code is written but NOT built or tested. Next: draft_claude_code_prompt, so Claude Code can "
                  "build and finish it. Tell the user honestly that it still needs building.")


class DraftClaudeCodePrompt(_FileSkill):
    name = "draft_claude_code_prompt"
    description = ("Prepare a finished, ready-to-paste instruction for Claude Code (the coding agent) to build, test, fix "
                   "and finish a project, and copy it to the clipboard. Write the complete prompt yourself: what the "
                   "app must do, the project folder, the platforms (Android/iPhone/Mac/Windows), what is already "
                   "written, and what 'done' means. Use after write_app_project, or whenever the user wants something "
                   "built that needs installing tools or compiling.")
    keywords = "claude code prompt build finish compile app developer hand over coding agent instruction"
    triggers = BUILD + r"|\bclaude code\b"
    parameters = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "the complete instruction for Claude Code"},
            "project": {"type": "string", "description": "project name used with write_app_project, if any"},
        },
        "required": ["prompt"],
    }

    def run(self, prompt: str, project: str = "") -> str:
        text = (prompt or "").strip()
        if len(text) < 40:
            raise SkillError("the prompt is too short: write the full instruction (what to build, where, what done means)")
        saved = ""
        if project:
            root = project_dir(self, project)
            root.mkdir(parents=True, exist_ok=True)
            (root / "CLAUDE_CODE_PROMPT.md").write_text(text + "\n", encoding="utf-8")
            saved = f" It's also saved in {root / 'CLAUDE_CODE_PROMPT.md'}."
        copied = True
        try:
            import pyperclip
            pyperclip.copy(text)
        except Exception:
            copied = False
        return (("Copied the Claude Code prompt to the clipboard." if copied else "Couldn't reach the clipboard.") + saved
                + " Tell the user: open Claude Code in the project folder and paste it; Claude Code installs what's "
                  "needed and builds the app. An iPhone build needs a Mac (or a cloud build); Android builds anywhere."
                + f"\n\n--- prompt ---\n{text[:1500]}")


class BuildAndroidApp(_FileSkill):
    name = "build_app"
    description = ("Build a real phone app BY YOURSELF from a description, for Android AND iPhone: Tony creates the "
                   "project, writes the code, checks it, compiles the Android app here and repairs errors, and builds the "
                   "iPhone version on GitHub's cloud Macs (needs a saved GitHub token). Results go to the Desktop. Runs in "
                   "the background and Tony announces the result; it installs its own tools first if needed. Best for "
                   "simple apps (a few screens, forms, lists, notes, calculators, trackers). Give a full description.")
    keywords = "build app android apk application make create develop mobile phone flutter compile yourself"
    triggers = BUILD
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "short app name, e.g. 'Expense Tracker'"},
            "description": {"type": "string", "description": "everything the app should do, screen by screen. To build "
                                                             "an app again / carry on after a failed build, give its "
                                                             "name and leave this empty"},
        },
        "required": ["name"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        from jarvis import appbuilder as ab
        extra = "" if ab.ready(self.ctx.config or {}) else "install the app-building tools (5-8 GB download) and then "
        from jarvis import cloudbuild as cb
        where = "for Android and iPhone (iPhone on GitHub's cloud Macs)" if cb.configured() else "for Android"
        return (f"{extra}build the app '{args.get('name')}' {where} myself (in the background; uses a good part of "
                "today's AI allowance)")

    def run(self, name: str, description: str = "") -> str:
        from jarvis import appbuilder as ab
        cfg = self.ctx.config or {}
        if len((description or "").split()) < 8:
            before = ab.previous_description(cfg, name)   # "build PureStatus again": carry on with the earlier one
            if not before:
                raise SkillError("the description is too short to build from: say what the app does, screen by screen")
            description = before
        first = "" if ab.ready(cfg) else ("First I'm installing the app-building tools (one time: 5-8 GB, roughly 30-90 "
                                         "minutes), then the build starts by itself. ")
        app = getattr(self.ctx, "app", None)
        rt = getattr(app, "runtime", None)

        def notify(msg: str) -> None:
            if rt is not None:
                rt.say(msg, alert=True, remember=True)

        try:
            ab.start_job(name, description, self.ctx.router, cfg, notify)
        except ab.AppBuildError as e:
            raise SkillError(str(e)) from e
        from jarvis import cloudbuild as cb
        ios = ("The iPhone version is built on GitHub's cloud Macs afterwards." if cb.configured() else
               "Only Android for now: for the iPhone version I need a GitHub token (iPhone apps can only be compiled on "
               "a Mac, so I'd use GitHub's cloud Macs). The user can paste one to me, or run: jarvis secret GITHUB_TOKEN")
        return (first + f"Started building '{name}'. It runs in the background and takes roughly 10-40 minutes on this "
                "computer; I'll announce it when the app is on the Desktop, or say exactly why if I can't finish it. "
                f"Ask 'how is the app build going?' any time. {ios} Nobody needs to be at the computer.")


class AppTools(_FileSkill):
    name = "app_tools"
    description = ("Tony's own app-building tools. action 'status': are the tools installed, and how any current build is "
                   "going. action 'install': install the Android build tools once (Flutter, Java, Android SDK: 5-8 GB, "
                   "30-90 minutes, runs in its own window).")
    keywords = "app build tools install setup flutter android sdk status progress how is the build going"
    triggers = r"\b(app|apk|build)\b.*\b(tools?|set ?up|install|status|progress|going|ready|done)\b|\bhow is (the|my) (app|build)\b"
    direct = r"\bhow('s| is) (the|my) (app )?build\b|\bapp build (status|progress)\b"
    parameters = {"type": "object", "properties": {"action": {"type": "string", "enum": ["status", "install"], "default": "status"}}}

    def is_risky(self, args: dict) -> bool:
        return args.get("action") == "install"

    def describe_call(self, args: dict) -> str:
        return "install the Android app-building tools (5-8 GB download) in a new window"

    def run(self, action: str = "status") -> str:
        from jarvis import appbuilder as ab
        cfg = self.ctx.config or {}
        if action == "install":
            import subprocess
            import sys
            kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE} if sys.platform == "win32" else {}
            subprocess.Popen([sys.executable, "-m", "jarvis", "app-setup"], **kw)
            return ("Started installing the app-building tools in a new window (5-8 GB; 30-90 minutes on Wi-Fi). Keep "
                    "that window open until it says Done. It can be run again safely if it stops.")
        left = ab.missing(cfg)
        tools = "App-building tools: installed." if not left else "App-building tools: NOT installed (missing " + ", ".join(left) + ")."
        return tools + "\n" + ab.job_status()
