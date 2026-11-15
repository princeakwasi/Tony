"""Tony builds things himself: websites, programs, games and tools with build_project (jarvis/builder.py: write,
run, test, repair, until it works), phone apps with build_app (jarvis/appbuilder.py). No outside coding tool.

write_app_project (just put given source files in a folder) and draft_claude_code_prompt remain for when the user
explicitly asks for only the files, or for a prompt for Claude Code.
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
    description = ("ONLY write given source files into a project folder (Documents/Projects/<name>), without running or "
                   "testing them. Use only when the user asks for just the code files. To BUILD something that works "
                   "(website, program, game, tool) use build_project; for a phone app use build_app.")
    keywords = "write source files folder code only save project files"
    triggers = r"\b(just|only) (write|save|give me) (the )?(code|source|files)\b|\bsource files\b"
    trigger_only = True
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
                + "\nThe files are written but NOT run or tested. To make it work for real, use build_project (it "
                  "runs, tests and repairs). Tell the user honestly that this is untested code.")


class DraftClaudeCodePrompt(_FileSkill):
    name = "draft_claude_code_prompt"
    description = ("ONLY when the user themselves asks for a prompt for Claude Code: write a ready-to-paste instruction "
                   "and copy it to the clipboard. Never use this instead of building: Tony builds with build_project "
                   "and build_app himself.")
    keywords = "claude code prompt coding agent instruction"
    triggers = r"\bclaude code\b"
    trigger_only = True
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

        description = with_own_words(self.ctx, description)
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


OWN_WORDS = "\n\nThe user's own words (authoritative: where they differ from the text above, follow these): "


def with_own_words(ctx, text: str) -> str:
    """Whoever writes the code gets what the user actually said, not only the chat model's summary of it."""
    said = " ".join((getattr(ctx, "task_text", "") or getattr(ctx, "user_text", "") or "").split())
    if len(said.split()) < 8 or said in text or OWN_WORDS.strip() in text:
        return text
    return text + OWN_WORDS + said[:2500]


BUILD_THING = (r"\b(build|make|create|develop|code|write|design)\b.{0,60}\b(website|web ?site|web ?page|web ?app|"
               r"program|game|software|tool|script|calculator|tracker|dashboard|bot|utility|converter|generator|"
               r"planner|quiz|portfolio|system)\b|\b(change|add|fix|update|improve|remove)\b.{0,60}\b(in|to|on|from) "
               r"(the|my) (website|site|program|game|tool|project|app)\b|\bbuild .{0,40} again\b")


class BuildProject(_FileSkill):
    name = "build_project"
    description = ("BUILD a working website, program, game or tool BY YOURSELF from a description: Tony writes all the "
                   "code, then really runs and tests it (pages opened in a browser, programs started, their tests run, "
                   "servers fetched), repairs what fails, and repeats until it works. Runs in the background; he "
                   "announces the result with the folder and how to start it. Also CHANGES a project he built before "
                   "(same name + change), and continues one that didn't finish (same name, nothing else). For phone "
                   "apps (Android/iPhone) use build_app instead. Never hand building to another tool or to the user.")
    keywords = ("build make create website web page web app program game tool script software python html javascript "
                "flask calculator tracker dashboard change fix add feature project yourself exe")
    triggers = BUILD_THING
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "short project name, e.g. 'Budget Planner' (the same name to "
                                                      "change or continue an earlier project)"},
            "description": {"type": "string", "description": "everything it should do: screens/pages, features, data it "
                                                             "keeps. Empty to continue or change an existing project"},
            "kind": {"type": "string", "enum": ["auto", "website", "python", "webapp"], "default": "auto",
                     "description": "website = pages/games in the browser; python = a program or tool; webapp = needs "
                                    "a server; auto = Tony picks the simplest"},
            "change": {"type": "string", "description": "for an existing project: what to add, fix or change"},
            "make_exe": {"type": "boolean", "default": False,
                         "description": "also pack a python program into one .exe file anyone can run"},
        },
        "required": ["name"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        what = f"change '{args.get('name')}': {str(args.get('change'))[:120]}" if args.get("change") \
            else f"build '{args.get('name')}' myself"
        return (f"{what}: write the code, run and test it on this computer, and repair it until it works (in the "
                "background; uses part of today's AI allowance)")

    def run(self, name: str, description: str = "", kind: str = "auto", change: str = "", make_exe: bool = False) -> str:
        from jarvis import builder as b
        cfg = self.ctx.config or {}
        try:
            root = b.projects_dir(cfg) / b.folder_name(name)
        except b.BuildError as e:
            raise SkillError(str(e)) from e
        exists = bool(b.read_meta(root))
        if not exists and len((description or "").split()) < 6:
            known = ", ".join(p["name"] for p in b.list_projects(cfg)[:10])
            raise SkillError("the description is too short to build from: say what it should do (pages or screens, "
                             "features, what it remembers)" + (f". Projects I've built: {known}" if known else ""))
        app = getattr(self.ctx, "app", None)
        rt = getattr(app, "runtime", None)

        def notify(msg: str) -> None:
            if rt is not None:
                rt.say(msg, alert=True, remember=True)

        if change and exists:
            change = with_own_words(self.ctx, change)
        elif description:
            description = with_own_words(self.ctx, description)
        try:
            b.start_job(name, description, self.ctx.router, cfg, notify, kind="" if kind == "auto" else kind,
                        change=change, exe=bool(make_exe))
        except b.BuildError as e:
            raise SkillError(str(e)) from e
        doing = ("Making that change to" if change and exists else "Carrying on with" if exists and not description
                 else "Started building")
        return (f"{doing} '{name}'. I write the code, run it, test it and fix what fails, in the background (usually "
                f"3-15 minutes); I'll tell you when it works, with the folder ({root}) and how to start it, or exactly "
                "what's still wrong. Ask 'how is the build going?' any time.")


class MyProjects(_FileSkill):
    name = "my_projects"
    description = "The websites, programs and tools Tony has built on this computer (name, kind, folder), and any build running now."
    keywords = "projects built list websites programs tools what have you built build status progress"
    triggers = r"\b(projects?|things|websites|programs) (you|tony|i)('ve| have)? (built|made)\b|\bmy projects\b"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis import builder as b
        rows = [f"- {p['name']} ({p['kind']}): {p['folder']}" for p in b.list_projects(self.ctx.config or {})]
        status = b.job_status()
        return (("Built so far:\n" + "\n".join(rows)) if rows else "I haven't built any project on this computer yet.") \
            + (f"\nRight now:\n{status}" if status else "")


class AppTools(_FileSkill):
    name = "app_tools"
    description = ("Tony's own app-building tools. action 'status': are the tools installed, and how any current build is "
                   "going. action 'install': install the Android build tools once (Flutter, Java, Android SDK: 5-8 GB, "
                   "30-90 minutes, runs in its own window).")
    keywords = "app build tools install setup flutter android sdk status progress how is the build going"
    triggers = r"\b(app|apk|build)\b.*\b(tools?|set ?up|install|status|progress|going|ready|done)\b|\bhow is (the|my) (app|build)\b"
    direct = r"\bhow('s| is) (the|my) (app |project |website |program )?build\b|\b(app )?build (status|progress)\b"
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
        from jarvis import builder as b
        other = b.job_status()
        return tools + "\n" + ab.job_status() + (f"\nOther builds:\n{other}" if other else "")
