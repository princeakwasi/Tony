from __future__ import annotations

import subprocess

from .base import Skill, SkillError


class Shell(Skill):
    name = "run_shell"
    keywords = "terminal command line bash git pip ls df"
    description = "Run a shell command on the user's computer and return its output. Always asks the user first."
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 300, "default": 30},
        },
        "required": ["command"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"run: {args.get('command')}"

    def run(self, command: str, timeout: int = 30) -> str:
        try:
            r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise SkillError(f"timed out after {timeout}s") from e
        out = (r.stdout + (f"\n[stderr]\n{r.stderr}" if r.stderr else "")).strip()
        return f"exit={r.returncode}\n{out[:8000]}"
