"""Tony's daily self-check: every morning he checks his own health and tells you only about what needs attention
(a rejected key, an allowance gone, drafts stuck, Google sign-in expired, updates paused, disk almost full...).

Cheap on purpose: one tiny request to each of his two main chat models, everything else is local or a single
sign-in check. `health_check` (skill) runs the same checks on demand and reports everything, OK lines included.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

Item = tuple[str, str, str]   # (OK | WARN | FAIL, area, plain words)


def _models(app) -> list[Item]:
    from jarvis.llm.client import error_detail
    from jarvis.llm.router import classify
    chain = [b for b in (app.router.chains.get("chat") or []) if not b.label.startswith("ollama/")]
    if not chain:
        return [("FAIL", "AI models", "no online AI model has a key: run  jarvis doctor  to see what's missing")]
    out, working = [], 0
    for b in chain[:2]:   # the two Tony uses most: a tiny request each
        try:
            b.chat([{"role": "user", "content": "Reply with the word OK."}], temperature=0)
            working += 1
            out.append(("OK", "AI models", f"{b.label} answers"))
        except Exception as e:
            kind, _ = classify(e)
            detail = error_detail(e).splitlines()[0][:120]
            if kind == "disable":
                out.append(("FAIL", "AI models", f"{b.label} rejects its key or model ({detail}): run  jarvis doctor"))
            elif kind == "rate_limit":
                out.append(("WARN", "AI models", f"{b.label}: today's free allowance is already used up"))
            else:
                out.append(("WARN", "AI models", f"{b.label} didn't answer ({detail})"))
    st = getattr(app.router, "state", {}) or {}
    for b in chain:
        s = st.get(b.label)
        if s is not None and str(getattr(s, "reason", "")).startswith("disabled"):
            out.append(("FAIL", "AI models", f"{b.label} was switched off after an error ({s.reason[9:90]}): run  jarvis doctor"))
    if working == 0 and len(chain) <= 2:
        out.append(("FAIL", "AI models", "none of the online models answered; Tony may not be able to reply"))
    return out


def _google(cfg: dict) -> list[Item]:
    g = cfg.get("google") or {}
    token = Path(os.path.expanduser(g.get("token", "~/.jarvis/google_token.json")))
    if not token.is_file():
        return []                                     # never set up: nothing to warn about
    try:
        from jarvis.integrations.google_auth import from_config
        from_config(cfg).headers()                    # refreshes the sign-in
        return [("OK", "Google", "signed in (Blogger)")]
    except Exception as e:
        return [("FAIL", "Google", f"Google sign-in stopped working ({str(e)[:100]}): say 'connect my Google account' to Tony (he sends a sign-in link)")]


def _blog(app) -> list[Item]:
    from jarvis.skills.base import SkillContext
    from jarvis.skills.blog import _save_log, blog_cfg, local_only_drafts
    ctx = SkillContext(config=app.cfg, memory=app.memory, router=app.router)
    if not blog_cfg(ctx).get("blogger_blog_id"):
        return []
    waiting = len(local_only_drafts(ctx))
    if not waiting:
        return [("OK", "Blog", "every draft is in Blogger")]
    last = max(_save_log(ctx), default=0)
    if time.time() - last > 26 * 3600:
        return [("WARN", "Blog", f"{waiting} draft(s) are waiting and none reached Blogger in the last day: ask me "
                                 "'how many drafts are waiting?'")]
    return [("OK", "Blog", f"{waiting} draft(s) still going into Blogger at the normal pace")]


def _telegram() -> list[Item]:
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return []
    from jarvis.integrations import telegram as tg
    bot = tg.CURRENT
    if bot is not None and not bot._running and tg.other_owner(bot.state_path):
        return [("OK", "Telegram", "connected in Tony's other window")]
    if bot is None or not bot._running:
        return [("WARN", "Telegram", "the Telegram link isn't running in this window")]
    if bot.last_error:
        return [("WARN", "Telegram", f"Telegram had trouble: {bot.last_error[:100]}")]
    return [("OK", "Telegram", "connected")]


def _updates() -> list[Item]:
    from jarvis import updater
    root = updater.repo_root()
    if root is None:
        return []
    code, dirty = updater.git(root, "status", "--porcelain", "--untracked-files=no")
    if code == 0 and dirty:
        return [("WARN", "Updates", "my files were edited on this computer, so I can't update myself: say 'fix it' and I'll put them safely aside")]
    return [("OK", "Updates", "self-updating normally")]


def _disk() -> list[Item]:
    try:
        free = shutil.disk_usage(Path.home()).free / 2**30
    except OSError:
        return []
    if free < 3:
        return [("FAIL", "Disk", f"only {free:.1f} GB free: downloads, builds and videos will fail")]
    if free < 8:
        return [("WARN", "Disk", f"{free:.1f} GB free: getting low")]
    return [("OK", "Disk", f"{free:.0f} GB free")]


def _my_skills(app) -> list[Item]:
    """The skills Tony wrote himself: one that didn't load (an update changed something it used, a missing part...)
    would otherwise just be missing without a word."""
    from jarvis.skills.custom import COPIES_DIR, LOAD_PROBLEMS, RESTORED, SET_ASIDE, SUSPECT, custom_dir
    d = custom_dir(app.cfg)
    if "(skills folder)" in LOAD_PROBLEMS:
        return [("WARN", "My own skills", LOAD_PROBLEMS["(skills folder)"])]
    files = [f for f in d.glob("*.py") if not f.name.startswith("_")] if d.is_dir() else []
    aside = (f" (I moved {len(SET_ASIDE)} stray copies of my own built-in files out of that folder into "
             f"{d / COPIES_DIR}: they were never skills of mine and can't load from there)") if SET_ASIDE else ""
    aside += (f" (I put back {', '.join(RESTORED)}: I had disabled them for using something a skill didn't have, "
              "and skills have it now)") if RESTORED else ""
    if not files:
        return [("OK", "My own skills", "none yet" + aside)] if aside else []
    bad = {k: v for k, v in LOAD_PROBLEMS.items() if any(f.stem == k for f in files)}
    from jarvis.skill_repair import short
    bad.update({k: "loaded, but will crash when run: " + short(v) for k, v in SUSPECT.items()
                if k not in bad and any(f.stem == k for f in files)})
    if bad:
        return [("WARN", "My own skills", f"{len(bad)} of {len(files)} need fixing: "
                 + "; ".join(f"{k} ({v[:240]})" for k, v in sorted(bad.items()))
                 + ". Say “fix them” and I'll rewrite them myself (each is checked before it's installed; the old "
                   "versions are kept)" + aside)]
    return [("OK", "My own skills", f"{len(files)} loaded" + aside)]


def run_checks(app) -> list[Item]:
    items: list[Item] = []
    for fn in (lambda: _models(app), lambda: _google(app.cfg), lambda: _blog(app), _telegram, _updates, _disk,
               lambda: _my_skills(app)):
        try:
            items += fn()
        except Exception as e:   # a broken check must not hide the others
            log.warning("self-check part failed: %s", e)
    return items


def report(items: list[Item], only_problems: bool) -> str:
    bad = [i for i in items if i[0] != "OK"]
    if only_problems:
        if not bad:
            return ""
        return (f"🩺 Morning self-check: {len(bad)} thing(s) need attention:\n"
                + "\n".join(f"- {area}: {text}" for _, area, text in bad))
    mark = {"OK": "✅", "WARN": "⚠️", "FAIL": "❌"}
    head = "All good." if not bad else f"{len(bad)} thing(s) need attention."
    return head + "\n" + "\n".join(f"{mark[s]} {area}: {text}" for s, area, text in items)


def daily(app, say) -> None:
    """The morning job: tell the user only if something is wrong (or always, with selfcheck.report_ok)."""
    sc = app.cfg.get("selfcheck") or {}
    items = run_checks(app)
    text = report(items, only_problems=not sc.get("report_ok", False))
    log.info("self-check: %s", "; ".join(f"{s} {a}: {t}" for s, a, t in items))
    try:                                              # find -> ask -> fix -> verify -> report (repair.py)
        from jarvis import repair
        problems = repair.find(app)
    except Exception as e:
        log.warning("self-check: couldn't look for repairs: %s", e)
        problems = []
    if problems and any(p.fixable for p in problems) and sc.get("offer_fixes", True):
        import threading
        covered = {p.area for p in problems}
        rest = [i for i in items if i[0] != "OK" and i[1] not in covered]
        if rest:                                      # things with no repair (e.g. today's allowance used up)
            say(report(rest, only_problems=True))
        threading.Thread(target=lambda: repair.offer(app, say, problems=problems), daemon=True,
                         name="repair-offer").start()   # waits for the user's yes without holding up anything else
        return
    try:                                              # once a week, surface security findings (report-only here)
        from jarvis import safety_audit
        sec = safety_audit.find(app)
        if sec and sc.get("security_weekly", True):
            import json
            import time as _t
            last = 0.0
            try:
                last = float(app.memory.kv_get("selfcheck:security", "0") or 0)
            except (ValueError, AttributeError):
                last = 0.0
            if _t.time() - last >= 7 * 86400:
                app.memory.kv_set("selfcheck:security", str(_t.time()))
                say(safety_audit.describe(sec))
    except Exception as e:
        log.warning("self-check: security scan failed: %s", e)
    if text:
        say(text)
