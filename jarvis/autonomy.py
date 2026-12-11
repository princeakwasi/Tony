"""What Tony may do when the user doesn't answer (asleep, away): the user's own settings, in one place.

Two kinds of 'doing it without a yes':
  1. When an approval question gets NO answer for a while (`no_answer_minutes`), Tony goes ahead with ordinary
     actions (clicking, typing, browsing, publishing and sharing on the user's own blog, building in his own folder)
     and tells the user afterwards. A short NEVER list always waits for a real yes: deleting, removing or overwriting
     things, running commands or code, installing/uninstalling, shutting down, closing/killing programs, emailing
     people, and anything about money or passwords.
  2. Self-repair: problems that only touch Tony's own machinery (a model switched off, his Edge window closed, the
     Telegram link down, drafts stuck, his own old files filling the disk) are fixed by himself as soon as he notices,
     with a report afterwards. Repairs that change the user's things (closing tabs, deleting drafts) still ask.

The user can switch both off ('always wait for me') or back on ('do it yourself when I don't answer').
"""
from __future__ import annotations

import datetime as dt
import re

# tools that never run on a missing answer, whatever the settings say
NEVER = frozenset({
    "run_shell", "run_python", "send_email", "delete_file", "move_file", "write_file", "create_skill",
    "remove_custom_skill", "delete_note", "delete_procedure", "delete_schedule_item", "forget_memory",
    "remove_calendar_event", "kill_process", "close_app", "install_app", "uninstall_app", "computer_power",
    "browser_close", "write_app_project",
    "run_security_tool", "install_security_tool",   # security tools always need a live yes, never run while away
})
# ...nor any action whose description says it would do something like this
DANGER = re.compile(r"\b(delet\w*|remov\w*|eras\w*|wip\w*|format\w*|uninstall\w*|unpublish\w*|trash\w*|discard\w*|"
                    r"overwrit\w*|pay|payment|buy|purchas\w*|order|transfer|money|bank|card|subscri\w*|shut ?down|"
                    r"restart|reboot|log ?off|sign out|close|kill|quit|password|administrator|as admin|"
                    r"run (this|the|a) command|powershell|command prompt|command line|terminal|cmd)\b|alt\s*\+\s*f4|ctrl\s*\+\s*[wq]\b", re.I)


def _minutes(v, default: float) -> float:
    """A typed setting ('jarvis set autonomy.no_answer_minutes 15 mins') must never crash the approval path."""
    if v in (None, "", 0, False):
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        m = re.match(r"\s*(\d+(?:\.\d+)?)", str(v))
        return float(m.group(1)) if m and float(m.group(1)) else default


def _names(v) -> frozenset:
    """'post_social, blog_publish' or a list. (frozenset('post_social') would be a set of LETTERS: the user's
    'never go ahead without me on this' would silently protect nothing.)"""
    if not v:
        return frozenset()
    items = re.split(r"[,\s]+", v) if isinstance(v, str) else v if isinstance(v, (list, tuple, set, frozenset)) else [v]
    return frozenset(s for s in (str(x).strip() for x in items) if s)


def settings(cfg: dict | None) -> dict:
    a = ((cfg or {}).get("autonomy") or {})
    if not isinstance(a, dict):
        a = {}
    mode = str(a.get("when_no_answer", "proceed")).lower()
    repair = str(a.get("self_repair", "auto")).lower()
    return {"when_no_answer": mode if mode in ("proceed", "wait") else "proceed",
            "minutes": max(1.0, min(_minutes(a.get("no_answer_minutes"), 10.0), 180.0)),
            "self_repair": repair if repair in ("auto", "ask") else "auto",
            "check_minutes": max(5.0, _minutes(a.get("repair_check_minutes"), 30.0)),
            "never": NEVER | _names(a.get("never")),
            "quiet_hours": str(a.get("quiet_hours") or "").strip()}


def may_proceed(s: dict, name: str, desc: str, args: dict | None = None) -> tuple[bool, str]:
    """Can this action go ahead if the user doesn't answer? -> (yes?, why not in words)"""
    if s["when_no_answer"] != "proceed":
        return False, "you asked me to always wait for your answer"
    if name in s["never"]:
        return False, "it's on the list of things I never do without your yes"
    if args and str((args or {}).get("command") or "").strip():
        return False, "it runs a command"
    if DANGER.search(desc or ""):
        return False, "it would delete, remove, close or pay for something, or run a command"
    return True, ""


def quiet_now(s: dict, now: dt.datetime | None = None) -> bool:
    """Inside the user's quiet hours ('23:00-07:00')? Then Tony doesn't ring them for approvals."""
    m = re.fullmatch(r"(\d{1,2}):?(\d{2})?\s*-\s*(\d{1,2}):?(\d{2})?", s.get("quiet_hours") or "")
    if not m:
        return False
    now = now or dt.datetime.now()
    start = int(m.group(1)) * 60 + int(m.group(2) or 0)
    end = int(m.group(3)) * 60 + int(m.group(4) or 0)
    t = now.hour * 60 + now.minute
    return start <= t < end if start < end else (t >= start or t < end)


def describe(s: dict) -> str:
    if s["when_no_answer"] == "proceed":
        first = (f"If you don't answer an approval within {s['minutes']:g} minutes, I go ahead with ordinary actions "
                 "(clicking, typing, browsing, publishing and sharing on your blog, building) and tell you after. ")
    else:
        first = "I always wait for your answer before any action that needs approval. "
    never = ("I never do these without your yes: deleting, removing or overwriting things, running commands or code, "
             "installing or uninstalling, shutting down, closing programs, emailing people, money or passwords. ")
    repair = ("Problems with my own machinery (a model switched off, my Edge window, the Telegram link, stuck drafts, "
              "my own old files) I fix by myself as soon as I notice, and report after; fixes that touch your things "
              "still ask." if s["self_repair"] == "auto" else "I ask before fixing anything.")
    quiet = f" Quiet hours {s['quiet_hours']}: I don't ring you for approvals then." if s["quiet_hours"] else ""
    return first + never + repair + quiet
