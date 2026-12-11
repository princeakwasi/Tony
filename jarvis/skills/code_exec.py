"""Run Python for data analysis, conversions, file processing, plotting.

This is NOT a security sandbox: the code runs as the user, in an isolated interpreter (-I) with a
timeout, in a scratch directory. The confirmation prompt (showing the code) is the safety boundary."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from jarvis.config import expand

from .base import Skill, SkillError


class RunPython(Skill):
    name = "run_python"
    keywords = "script code pandas analyse analyze csv excel chart plot compute"
    description = ("Write and run a Python script for anything needing real computation: data analysis, statistics, "
                   "processing CSV/Excel files, generating charts, string manipulation. print() the results.")
    parameters = {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "complete Python script; print what you need to see"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 120, "default": 30},
        },
        "required": ["code"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        code = args.get("code", "")
        return "run this Python:\n" + "\n".join("    " + ln for ln in code.splitlines()[:40]) + ("\n    ..." if code.count("\n") > 40 else "")

    def precheck(self, args: dict) -> str | None:
        from jarvis import selfguard
        return selfguard.code_reason(args.get("code") or "")

    def workdir(self) -> Path:
        w = self.ctx.config.get("python", {}).get("workdir")
        d = expand(w) if w else Path(tempfile.gettempdir()) / "jarvis-python"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def run(self, code: str, timeout: int = 30) -> str:
        wd = self.workdir()
        script = wd / "_jarvis_script.py"
        script.write_text(code, encoding="utf-8")
        try:
            r = subprocess.run([sys.executable, "-I", str(script)], cwd=wd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise SkillError(f"script timed out after {timeout}s") from e
        out = r.stdout.strip()
        if r.returncode != 0:
            return f"exit={r.returncode}\n{out[-3000:]}\n[stderr]\n{r.stderr.strip()[-3000:]}\n(working dir: {wd})"
        return (out[:8000] or "(no output: did you print the result?)") + f"\n(working dir: {wd})"
