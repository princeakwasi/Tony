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
