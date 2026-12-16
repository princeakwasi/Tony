"""Tony asks Claude Code (the `claude` program in the user's terminal) to fix something, and reports what it did.

Used for problems that are code: a page that won't show ads, a broken ads.txt, something wrong in Tony himself. It runs
headless (`claude -p`, the task goes in on stdin) in one folder, and always asks the user first. By default it may only
read and edit files there; running commands (tests, installs) is a separate yes. It can't fix anything that lives in an
online account (an AdSense policy warning, payments): those are settings on Google's side for the user to do.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .base import Skill, SkillError

READ_EDIT = "Read,Glob,Grep,Edit,Write"
MAX_OUT = 6000


def find_claude() -> str | None:
    """The `claude` program: on PATH, or where npm / the installer put it on Windows and Mac."""
    for name in ("claude", "claude.cmd", "claude.exe"):
        p = shutil.which(name)
        if p:
            return p
    home = Path.home()
    for cand in (home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude",
                 Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd", home / ".local" / "bin" / "claude.exe"):
        if cand.is_file():
            return str(cand)
    return None


def tony_folder() -> Path:
    return Path(__file__).resolve().parents[2]


def pick_folder(folder: str, config: dict) -> Path:
    """The folder Claude Code works in: Tony's own by default; any other must exist and be inside the user's home."""
    cfg = (config or {}).get("claude_code") or {}
    chosen = (folder or "").strip() or str(cfg.get("folder") or "") or str(tony_folder())
    p = Path(chosen).expanduser().resolve()
    if not p.is_dir():
        raise SkillError(f"there's no folder {p}")
    home = Path.home().resolve()
    if p != tony_folder() and home not in p.parents and p != home:
        raise SkillError("I only let Claude Code work in my own folder or somewhere inside your home folder.")
    if p == home:
        raise SkillError("name the project folder, not your whole home folder.")
    return p


def build_command(exe: str, allow_commands: bool) -> list[str]:
    tools = READ_EDIT + (",Bash" if allow_commands else "")
    return [exe, "-p", "--output-format", "text", "--allowedTools", tools]


class AskClaudeCode(Skill):
    name = "ask_claude_code"
    description = ("Ask Claude Code, running in the user's terminal on this computer, to fix or change CODE and report back: "
                   "'have Claude fix the ads.txt / the ad code on the blog', 'ask Claude Code to fix this error in "
                   "yourself'. Give it the task in full, with what is wrong and what the error says. Always asks the user "
                   "first. It can read and edit files in one folder (your own by default); allow_commands=true also lets it "
                   "run commands such as tests. It cannot change online accounts (AdSense policy warnings, payments, site "
                   "verification): tell the user those are settings on Google's side, and what to click.")
    keywords = ("claude code terminal fix code ask claude adsense ads.txt ad code blog broken error bug repair developer "
                "have claude fix")
    triggers = (r"\b(ask|have|tell|let|get|use)\s+claude( code)?\b[^.?!\n]{0,40}\b(fix|change|check|look|repair|solve|sort)"
                r"|\bclaude code\b")
    parameters = {"type": "object", "properties": {
        "task": {"type": "string", "description": "everything Claude Code needs: what is wrong, the exact error, what 'fixed' means"},
        "folder": {"type": "string", "description": "the project folder (empty = Tony's own folder)"},
        "allow_commands": {"type": "boolean", "default": False, "description": "also let it run commands (tests, installs)"},
        "timeout": {"type": "integer", "minimum": 30, "maximum": 1800, "default": 600}},
        "required": ["task"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        try:
            where = str(pick_folder(args.get("folder", ""), self.ctx.config))
        except SkillError:
            where = args.get("folder") or "my own folder"
        cmds = " and RUN COMMANDS" if args.get("allow_commands") else " (read and edit files only)"
        return f"start Claude Code in {where}{cmds}, with this task: {str(args.get('task'))[:300]}"

    def run(self, task: str, folder: str = "", allow_commands: bool = False, timeout: int = 600) -> str:
        if not (task or "").strip():
            raise SkillError("tell me what Claude Code should fix")
        exe = find_claude()
        if exe is None:
            raise SkillError("Claude Code isn't installed on this computer, or I can't find it. Install it with "
                             "`npm install -g @anthropic-ai/claude-code`, then run `claude` once in a terminal and log in "
                             "(that login needs you at the keyboard; I can't do it for you), then ask me again.")
        where = pick_folder(folder, self.ctx.config)
        kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
        try:
            p = subprocess.run(build_command(exe, allow_commands), input=task, cwd=str(where), capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=int(timeout), **kw)
        except subprocess.TimeoutExpired:
            raise SkillError(f"Claude Code was still working after {int(timeout) // 60} minutes, so I stopped waiting. "
                             "It may have changed some files: check them before running anything.") from None
        except OSError as e:
            raise SkillError(f"I couldn't start Claude Code: {e}") from e
        out = ((p.stdout or "").strip() or (p.stderr or "").strip())[-MAX_OUT:]
        if p.returncode != 0:
            hint = " It may not be logged in: run `claude` once in a terminal." if "login" in out.lower() or "auth" in out.lower() else ""
            raise SkillError(f"Claude Code stopped with an error (exit {p.returncode}).{hint}\n{out}")
        return f"Claude Code finished in {where}. What it said:\n{out or '(nothing)'}"
