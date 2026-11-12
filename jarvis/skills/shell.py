from __future__ import annotations

import re
import subprocess
import sys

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

    def precheck(self, args: dict) -> str | None:
        if re.match(r"\s*(jarvis|tony)\s+google-auth\b", args.get("command") or "", re.I):
            return ("don't run google-auth in a shell (it waits for a browser on this computer). Use connect_google: "
                    "it sends the user a sign-in link that works from their phone.")
        return None

    def run(self, command: str, timeout: int = 30) -> str:
        command = own_cli(command)
        try:
            r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise SkillError(f"timed out after {timeout}s") from e
        out = (r.stdout + (f"\n[stderr]\n{r.stderr}" if r.stderr else "")).strip()
        return f"exit={r.returncode}\n{out[:8000]}"


def own_cli(command: str) -> str:
    """'jarvis doctor' -> '"<this python>" -m jarvis doctor': Tony's own command isn't on PATH in every terminal
    (on Windows it lives in the .venv), but the Python running Tony always has it."""
    m = re.match(r"\s*jarvis(\.exe)?(?=\s|$)", command or "", re.I)
    return f'"{sys.executable}" -m jarvis' + command[m.end():] if m else command
