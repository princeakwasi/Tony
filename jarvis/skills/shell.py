from __future__ import annotations

import re
import sys

from .base import Skill, SkillError


class Shell(Skill):
    name = "run_shell"
    keywords = ("terminal command line bash git pip ls df powershell cmd command prompt run this command script "
                "administrator admin elevated ipconfig netstat dir winget choco mac zsh terminal sudo")
    description = ("Run a command on the user's computer in PowerShell or Command Prompt (shell='powershell' or 'cmd') "
                   "and return its output (on a Mac it runs in Terminal's own shell, zsh, whatever shell is chosen; "
                   "PowerShell only if pwsh is installed). as_admin=true runs it as administrator (Windows asks "
                   "'allow changes?' on the laptop; a Mac asks for its password in a box on its screen; never put "
                   "sudo in a captured command). visible=true opens it in a window they can see instead. Always asks the user first. "
                   "Run exactly the command they gave, as they typed it (quotes, paths with spaces, &&, pipes and "
                   "several lines all work); report its real output and exit code. Nobody can type into it while it "
                   "runs: for a Yes/No prompt use the command's own yes switch (/q, /y, -Force) or visible=true. Long "
                   "jobs: a bigger timeout (up to 1800 s). To install/uninstall apps prefer install_app / "
                   "uninstall_app.")
    triggers = (r"\b(powershell|command prompt|cmd|terminal|command line|run (this|the|a) command|in my (shell|console))\b"
                r"|\b(ipconfig|netstat|ping|dir|winget|choco|sfc|chkdsk|tasklist|systeminfo|git|pip)\b")
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "shell": {"type": "string", "enum": ["cmd", "powershell"], "default": "cmd",
                      "description": "cmd = Command Prompt; powershell = PowerShell (use what the user said)"},
            "as_admin": {"type": "boolean", "default": False, "description": "run as administrator"},
            "visible": {"type": "boolean", "default": False,
                        "description": "open it in a window on the screen (stays open) instead of capturing output"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 1800, "default": 120},
        },
        "required": ["command"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        mac = __import__("platform").system() == "Darwin"
        where = ("Terminal" if mac else "PowerShell" if args.get("shell") == "powershell" else "Command Prompt")
        admin = ((" AS ADMINISTRATOR (the Mac will ask for its password on its screen)" if mac else
                  " AS ADMINISTRATOR (Windows will ask 'allow changes?' on the laptop)") if args.get("as_admin") else "")
        shown = " in a window on the screen" if args.get("visible") else ""
        return f"run in {where}{admin}{shown}:  {args.get('command')}"

    def precheck(self, args: dict) -> str | None:
        if re.match(r"\s*(jarvis|tony)\s+google-auth\b", args.get("command") or "", re.I):
            return ("don't run google-auth in a shell (it waits for a browser on this computer). Use connect_google: "
                    "it sends the user a sign-in link that works from their phone.")
        from jarvis import selfguard                       # commands run from the home folder (control.run_command)
        return selfguard.command_reason(args.get("command") or "")

    def run(self, command: str, shell: str = "cmd", as_admin: bool = False, visible: bool = False,
            timeout: int = 120) -> str:
        from jarvis.integrations import control
        if not (command or "").strip():
            raise SkillError("no command given")
        shell = "powershell" if str(shell).lower().startswith("power") else "cmd"
        command = own_cli(command)
        if visible:
            control.open_visible(command, shell)
            return f"Opened {'PowerShell' if shell == 'powershell' else 'Command Prompt'} on the screen running: {command}"
        if as_admin:
            code, out = control.run_as_admin(command, shell, timeout=max(60, int(timeout)))
        else:
            code, out = control.run_command(command, shell, timeout=int(timeout))
        if code == 1223:
            raise SkillError(out)
        return f"exit={code}\n{out[:control.MAX_OUT]}"


def own_cli(command: str) -> str:
    """'jarvis doctor' -> '"<this python>" -m jarvis doctor': Tony's own command isn't on PATH in every terminal
    (on Windows it lives in the .venv), but the Python running Tony always has it."""
    m = re.match(r"\s*jarvis(\.exe)?(?=\s|$)", command or "", re.I)
    return f'"{sys.executable}" -m jarvis' + command[m.end():] if m else command
