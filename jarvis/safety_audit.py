"""Tony checks his OWN safety, and the laptop's basics, and reports what to fix.

Tony is the biggest thing on this computer worth securing: he runs with the user's full account, no sandbox, now acts
while they're asleep, reads untrusted text (web pages, blog comments, emails, Telegram) and holds API keys and
sign-ins. This looks for the ways that could go wrong — a key file that could leak, approvals turned off, actions that
run unattended, the laptop's firewall off — and reports each with the one thing that fixes it. A few safe, reversible
fixes that only touch Tony's own files he can apply himself (with approval); the rest are the user's own decision or
need their hands, so they are reported, never changed silently.

Findings reuse repair.Problem, so `fix_problems` applies the fixable ones and checks them afterwards.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from jarvis.repair import Problem

SECRET_NAMES = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "NVIDIA_API_KEY", "DEEPSEEK_API_KEY",
                "CEREBRAS_API_KEY", "TELEGRAM_BOT_TOKEN", "GITHUB_TOKEN", "HF_TOKEN", "FACEBOOK_PAGE_TOKEN")
WIN = os.name == "nt"


def _env_files() -> list[Path]:
    base = Path("~/.jarvis").expanduser()
    out = []
    for p in (base / "env", base / "env.txt", base / ".env", Path(".env").resolve()):
        try:
            if p.is_file():
                out.append(p)
        except OSError:
            continue
    return out


# ---- what could go wrong -------------------------------------------------------------------------------------------

def _secrets_exposure(app) -> list[Problem]:
    out: list[Problem] = []
    for f in _env_files():
        # a key file inside a git repo could be committed and pushed
        try:
            from jarvis import updater
            root = updater.repo_root() if f == Path(".env").resolve() else None
            if root is not None:
                tracked = updater.git(root, "ls-files", "--error-unmatch", str(f))[0] == 0
                ignored = updater.git(root, "check-ignore", "-q", str(f))[0] == 0
                if tracked or not ignored:
                    def apply(root=root, f=f) -> str:
                        gi = root / ".gitignore"
                        line = f.name if f.parent == root else str(f)
                        body = gi.read_text(encoding="utf-8", errors="replace") if gi.is_file() else ""
                        if line not in body.split("\n"):
                            gi.write_text((body.rstrip("\n") + "\n" if body else "") + line + "\n", encoding="utf-8")
                        updater.git(root, "rm", "--cached", "--quiet", str(f))   # stop tracking it; the file stays
                        return f"added {line} to .gitignore and stopped git from tracking it (the file is untouched)"
                    out.append(Problem(
                        "sec.env_in_git", "Secrets",
                        f"your keys file {f.name} is inside a code folder git watches, so it could be uploaded with your code",
                        fix="add it to .gitignore and stop git tracking it (the file and your keys stay where they are)",
                        apply=apply, safe=True,
                        still=lambda root=root, f=f: updater.git(root, "check-ignore", "-q", str(f))[0] != 0))
        except Exception:
            pass
        # on Mac/Linux, a key file others on the machine can read
        if not WIN:
            try:
                mode = stat.S_IMODE(f.stat().st_mode)
            except OSError:
                mode = 0
            if mode & 0o077:
                def apply(f=f) -> str:
                    f.chmod(0o600)
                    return f"set {f.name} so only you can read it (chmod 600)"
                out.append(Problem("sec.env_perms", "Secrets",
                                   f"your keys file {f.name} can be read by other accounts on this computer",
                                   fix="make it readable only by you (chmod 600)", apply=apply, safe=True,
                                   still=lambda f=f: bool(stat.S_IMODE(f.stat().st_mode) & 0o077)))
    # a key sitting in Tony's log file
    try:
        from jarvis.logfile import log_path
        text = log_path().read_text(encoding="utf-8", errors="replace")[-200_000:] if log_path().is_file() else ""
        leaked = sorted({n for n in SECRET_NAMES for v in [os.environ.get(n)] if v and len(v) >= 12 and v in text})
        if leaked:
            lp = log_path()

            def apply(lp=lp) -> str:
                from jarvis.diagnostics import redact
                lp.write_text(redact(lp.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
                return f"removed the key(s) from {lp.name}"
            out.append(Problem("sec.key_in_log", "Secrets",
                               f"a real key ({', '.join(leaked)}) is sitting in my log file {lp.name}",
                               fix="blank the key(s) out of the log", apply=apply, safe=True,
                               still=lambda lp=lp, leaked=leaked: any(
                                   (os.environ.get(n) or "ZZ") in lp.read_text(encoding="utf-8", errors="replace")
                                   for n in leaked)))
    except Exception:
        pass
    return out


def _access_posture(app) -> list[Problem]:
    """Approval and autonomy: what can run with no human check. These are the user's own settings, so they are
    reported for them to decide, never changed by Tony."""
    cfg = getattr(app, "cfg", {}) or {}
    out: list[Problem] = []
    ap = cfg.get("approval") or {}
    mode = str(ap.get("mode", "actions")).lower()
    allow = set(ap.get("allow") or [])
    from jarvis.approval import FLOOR
    handed = sorted(allow & FLOOR)
    if mode == "none":
        out.append(Problem("sec.approve_none", "Approvals",
                           "approval is OFF (mode: none), so I do everything — delete, run commands, email, pay — "
                           "without ever asking; one wrong instruction can't be caught",
                           you="set approval.mode to 'actions' in config.yaml (ask before anything that changes "
                               "something), unless you truly want no checks", quiet_days=7))
    if handed:
        out.append(Problem("sec.floor_allowed", "Approvals",
                           f"these always-ask actions are on your 'never prompt' list: {', '.join(handed)} — they run "
                           "commands, code, email or delete files with no check",
                           you=f"remove {', '.join(handed)} from approval.allow in config.yaml unless you meant it",
                           quiet_days=7))
    try:
        from jarvis import autonomy
        s = autonomy.settings(cfg)
        if mode == "none" and s["when_no_answer"] == "proceed":
            out.append(Problem("sec.unattended", "Approvals",
                               "approvals are off AND I act when you don't answer — so actions run completely "
                               "unattended, including while you sleep",
                               you="turn one of them back on: approval.mode 'actions', or say 'always wait for me'",
                               quiet_days=7))
    except Exception:
        pass
    return out


def _update_posture(app) -> list[Problem]:
    cfg = getattr(app, "cfg", {}) or {}
    u = cfg.get("updates") or {}
    if u.get("auto", True) and not u.get("require_tests", True):
        return [Problem("sec.updates_untested", "Updates",
                        "I update myself automatically but the 'only install versions that passed their tests' guard "
                        "is off, so a broken or tampered version could install",
                        you="set updates.require_tests to true in config.yaml", quiet_days=7)]
    return []


def _telegram(app) -> list[Problem]:
    """If more than a couple of accounts are paired to control Tony, flag it — one of them may not be the user."""
    try:
        from jarvis.integrations import telegram as tg
        bot = tg.CURRENT
        if bot is None:
            return []
        extra = sorted(set(getattr(bot, "paired", set())) - set(getattr(bot, "allowed", set())))
        if len(extra) > 1:
            return [Problem("sec.telegram_paired", "Telegram",
                            f"{len(extra)} different Telegram accounts are paired and can control me; if one isn't "
                            "you, they can give me instructions",
                            you="if any aren't you, clear pairing: delete ~/.jarvis/telegram.json and pair again, or "
                                "set telegram.allowed_user_ids to only your own account", quiet_days=7)]
    except Exception:
        pass
    return []


# ---- the laptop's basics (Windows): report with the exact command, never changed silently ------------------------

def _run_ps(script: str, run=None, timeout: float = 25) -> str:
    if run is not None:
        out = run(script) or ""
    elif not WIN:
        return ""
    else:
        from jarvis.integrations.control import run_command
        code, out = run_command(script, "powershell", timeout)
        if code != 0:
            return ""
    return re.split(r"(?m)^\[errors\]$", out, maxsplit=1)[0].strip()   # the answer only, never the error stream


FIREWALL_PROFILES = ("Domain", "Private", "Public")


def _laptop(app, run=None) -> list[Problem]:
    if not WIN and run is None:
        return []
    out: list[Problem] = []
    fw = _run_ps("(Get-NetFirewallProfile | Where-Object Enabled -eq 'False').Name -join ','", run)
    off = [n for n in FIREWALL_PROFILES if n.lower() in {w.lower() for w in re.split(r"[\s,]+", fw or "")}]
    if off:   # only real profile names count: anything else (a note, an error) is no evidence it's off
        out.append(Problem("sec.firewall_off", "Laptop",
                           f"Windows Firewall is OFF for: {', '.join(off)}",
                           you="turn it on: Windows Security → Firewall & network protection, or run (as admin) "
                               "Set-NetFirewallProfile -Enabled True", quiet_days=14))
    enc = _run_ps("(Get-BitLockerVolume -MountPoint $env:SystemDrive).ProtectionStatus", run)
    if enc and enc.strip() in ("0", "Off"):
        out.append(Problem("sec.disk_unencrypted", "Laptop",
                           "your system drive isn't encrypted (BitLocker is off), so if the laptop is lost or stolen "
                           "your files and my keys can be read",
                           you="turn on device encryption: Settings → Privacy & security → Device encryption "
                               "(or BitLocker)", quiet_days=30))
    pend = _run_ps("(New-Object -ComObject Microsoft.Update.Session).CreateUpdateSearcher()."
                   "Search('IsInstalled=0 and Type=''Software''').Updates.Count", run)
    if pend and pend.strip().isdigit() and int(pend.strip()) >= 1:
        out.append(Problem("sec.updates_pending", "Laptop",
                           f"Windows has {pend.strip()} security/software update(s) waiting; unpatched holes are the "
                           "commonest way in",
                           you="install them: Settings → Windows Update → Check for updates", quiet_days=14))
    lock = _run_ps("(Get-ItemProperty 'HKCU:\\Control Panel\\Desktop' -Name ScreenSaveActive -EA SilentlyContinue)."
                   "ScreenSaveActive", run)
    if lock and lock.strip() == "0":
        out.append(Problem("sec.no_autolock", "Laptop",
                           "your screen never locks by itself, so anyone at the laptop while you're away can use me "
                           "and your accounts",
                           you="set it to lock: Settings → Accounts → Sign-in options → 'If you've been away', and a "
                               "screen-lock time", quiet_days=30))
    return out


def find(app, run=None) -> list[Problem]:
    """Every safety finding. A check that breaks never hides the others."""
    found: list[Problem] = []
    for fn in (lambda: _secrets_exposure(app), lambda: _access_posture(app), lambda: _update_posture(app),
               lambda: _telegram(app), lambda: _laptop(app, run)):
        try:
            found += fn()
        except Exception:
            continue
    return found


def describe(problems: list[Problem]) -> str:
    from jarvis.diagnostics import redact
    if not problems:
        return "🔒 I checked my own security and the laptop's basics and found nothing that needs attention."
    fixable = [p for p in problems if p.fixable]
    lines = [f"🔒 Security check: {len(problems)} thing(s) to look at."]
    by_area: dict[str, list[Problem]] = {}
    for p in problems:
        by_area.setdefault(p.area, []).append(p)
    for area, ps in by_area.items():
        lines.append(f"\n{area}:")
        for p in ps:
            tag = "I can fix this — " if p.fixable else ""
            lines.append(f"- {p.what}. {tag}{('Fix: ' + p.you) if p.you else ''}".rstrip())
    if fixable:
        lines.append(f"\nSay “fix them” and I'll do the {len(fixable)} I can (each needs your approval).")
    return redact("\n".join(lines))
