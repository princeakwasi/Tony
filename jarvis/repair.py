"""Tony fixes his own problems, with the user's approval, and reports back.

Before this, the daily self-check only TOLD the user what was wrong (and sometimes told them to run a command). Now
every known problem comes with the fix Tony can apply himself:

    find    -> the problems, each with what's wrong, what Tony would do about it, and what only the user can do
    approve -> the user sees exactly what will be done and says yes (a button on Telegram, or the usual prompt)
    fix     -> Tony applies each fix
    verify  -> he checks the problem is really gone (a fix that changed nothing is reported as not fixed)
    report  -> fixed / still there (why) / needs you (the one thing only the user can do)

Each repair is a small, known action (never a model inventing commands). Problems Tony can't fix himself (a rejected
key, a sign-in, a mistake in his own code) are said plainly, with the one thing the user has to do.

Blogger management: every half hour (not once a night) Tony checks the drafts in Blogger and deletes, by himself,
empty untitled ones (left by a mis-click) and exact second copies of a draft (same title, same text), keeping one copy
and any copy his own records use, and never anything touched in the last hour. Each deletion is written to
~/.jarvis/logs/draft_cleaner.log. Drafts that stop reaching Blogger for a day are sent in. A Blogger call that fails
on the way is tried once more, and a refused sign-in is renewed once before he says it needs reconnecting.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

OLD_DAYS = 14                     # Tony's own temporary files older than this may be deleted to free space


@dataclass
class Problem:
    id: str                                   # stable name, e.g. "updates.local_edits"
    area: str
    what: str                                 # what is wrong, in plain words
    fix: str = ""                             # what Tony will do about it ("" = he can't fix it himself)
    you: str = ""                             # the one thing only the user can do ("" = nothing)
    apply: Callable[[], str] | None = None    # does the fix -> what was done, in words (raises if it fails)
    still: Callable[[], bool] | None = None   # is the problem still there? (verification after the fix)
    safe: bool = False                        # only touches Tony's own machinery: may be done without asking
    quiet_days: int = 1                       # told at most once in this many days

    @property
    def fixable(self) -> bool:
        return self.apply is not None


# ---- finding ---------------------------------------------------------------------------------------------------

def _updates() -> list[Problem]:
    from jarvis import updater
    root = updater.repo_root()
    if root is None:
        return []
    files = updater.dirty_files(root)
    if not files:
        return []

    def apply() -> str:
        note = updater.set_aside_local_edits(root, files)
        if not note.get("ok"):
            raise RuntimeError(note.get("reason") or "couldn't put the files aside")
        return updater.set_aside_words(note) or f"put {len(files)} hand-edited file(s) safely aside"

    return [Problem("updates.local_edits", "Updates",
                    f"{len(files)} of my files were edited on this computer ({', '.join(files[:4])}"
                    + ("…" if len(files) > 4 else "") + "), so I can't update myself",
                    fix="put those edits safely aside (copies are kept, your settings are carried over) so updates work again",
                    apply=apply, still=lambda: bool(updater.dirty_files(root)), safe=True)]


def _models(app) -> list[Problem]:
    from jarvis.llm.client import error_detail
    router = getattr(app, "router", None)
    out: list[Problem] = []
    chain = [b for b in ((getattr(router, "chains", {}) or {}).get("chat") or []) if not b.label.startswith("ollama/")]
    state = getattr(router, "state", {}) or {}
    for b in chain:
        st = state.get(b.label)
        if st is None or not str(getattr(st, "reason", "")).startswith("disabled"):
            continue
        if re.search(r"\b402\b|credit", str(getattr(st, "reason", "")), re.I):
            continue                                     # out of paid credits: not something a retest fixes
        provider = b.label.split("/")[0]

        def test(b=b, st=st) -> None:
            b.chat([{"role": "user", "content": "Reply with the word OK."}], temperature=0)
            st.cooldown_until, st.reason, st.last_error = 0.0, "", ""

        def apply(b=b, test=test, provider=provider) -> str:
            try:
                test()
            except Exception as e:
                raise RuntimeError(f"it still fails ({error_detail(e).splitlines()[0][:100]}). Only you can fix this: "
                                   f"paste a new {provider} key to me here") from e
            return f"switched {b.label} back on (it answers again)"

        def still(st=st) -> bool:
            return str(getattr(st, "reason", "")).startswith("disabled")

        out.append(Problem(f"models.{b.label}", "AI models",
                           f"{b.label} was switched off after an error ({str(st.reason)[9:90]})",
                           fix="test it again and switch it back on if it answers",
                           you=f"if it still fails: paste a new {provider} key to me here", apply=apply, still=still, safe=True))
    if not chain:
        out.append(Problem("models.none", "AI models", "no online AI model has a key",
                           you="paste an API key to me here (Groq and Gemini are free)"))
    return out


def _credits(app) -> list[Problem]:
    """A PAID backup model whose credits have run out. Nothing is broken (the free models carry on), and topping up
    is the user's money: so it's only mentioned, at most once a week, and never 'fixed' by switching it back on."""
    router = getattr(app, "router", None)
    out, seen = [], set()
    for chain in ((getattr(router, "chains", {}) or {}).values()):
        for b in chain:
            st = (getattr(router, "state", {}) or {}).get(b.label)
            reason = str(getattr(st, "reason", "") or "")
            if b.label in seen or not (reason == "out of credits" or re.search(r"\b402\b|credit", reason, re.I)):
                continue
            seen.add(b.label)
            provider = b.label.split("/")[0]
            where = "https://openrouter.ai/settings/credits" if provider == "openrouter" else f"your {provider} account"
            out.append(Problem(f"models.credits.{b.label}", "AI models",
                               f"{b.label} is a PAID backup model and its {provider} credits have run out, so I've "
                               "set it aside (the free models do the work; nothing is broken)",
                               you=f"nothing, unless you want it back: add credits at {where}", quiet_days=7))
    return out


def _google(app, ctx) -> list[Problem]:
    cfg = getattr(app, "cfg", {}) or {}
    token = Path(os.path.expanduser((cfg.get("google") or {}).get("token", "~/.jarvis/google_token.json")))
    if not token.is_file():
        return []

    why = {"text": ""}

    def broken() -> bool:
        try:
            from jarvis.integrations.google_auth import from_config
            from_config(cfg).headers()
            return False
        except Exception as e:
            why["text"] = str(e)
            return True

    if not broken():
        return []
    weekly = "Publish app" in why["text"]            # Google's 7-day limit for 'Testing' apps: say the lasting fix
    you = "open that link and sign in once; I finish it myself"
    if weekly:
        m = re.search(r"open (https://console\.cloud\.google\.com/\S+), click 'Publish app'", why["text"])
        you += (". So it stops expiring every week: in Google Cloud " + (f"({m.group(1)}) " if m else "")
                + "click 'Publish app' once (your Google Cloud app is still in 'Testing', where Google ends sign-ins "
                  "after 7 days)")

    def apply() -> str:
        from jarvis.skills.google_connect import ConnectGoogle
        ConnectGoogle(ctx).run()
        return "sent you a fresh Google sign-in link"

    return [Problem("google.signin", "Google", "my Google sign-in stopped working (Blogger, Calendar)"
                    + (" (Google ends it every 7 days while your Google Cloud app is in 'Testing')" if weekly else ""),
                    fix="send you a fresh sign-in link", you=you,
                    apply=apply, still=broken)]


def _blog(app, ctx) -> list[Problem]:
    from jarvis.skills.blog import _save_log, blog_cfg, local_only_drafts
    if not blog_cfg(ctx).get("blogger_blog_id"):
        return []
    waiting = len(local_only_drafts(ctx))
    if not waiting or time.time() - max(_save_log(ctx), default=0) <= 26 * 3600:
        return []

    def apply() -> str:
        from jarvis.skills.blog import BlogSyncDrafts
        before = len(local_only_drafts(ctx))
        out = BlogSyncDrafts(ctx).run(max=5)
        sent = before - len(local_only_drafts(ctx))
        if sent <= 0:
            raise RuntimeError("Blogger took none of them: " + " ".join(str(out).split())[:200])
        return f"sent {sent} waiting draft(s) into Blogger ({before - sent} still to go at the normal pace)"

    return [Problem("blog.stuck_drafts", "Blog",
                    f"{waiting} draft(s) are waiting and none reached Blogger in the last day",
                    fix="send the waiting drafts into Blogger now (as private drafts; nothing is published)",
                    apply=apply, still=lambda: len(local_only_drafts(ctx)) >= waiting, safe=True)]


def _workdir(cfg: dict) -> Path:
    from jarvis.config import expand
    return expand(((cfg or {}).get("python") or {}).get("workdir", "~/jarvis-workspace"))


def old_files(cfg: dict, days: int = OLD_DAYS, now: float | None = None) -> list[Path]:
    """Tony's OWN old temporary files: screenshots, reports and set-aside copies. Never the user's files."""
    now = now or time.time()
    out: list[Path] = []
    for folder in (_workdir(cfg) / "screenshots", _workdir(cfg) / "reports"):
        if folder.is_dir():
            out += [f for f in folder.iterdir() if f.is_file() and now - f.stat().st_mtime > days * 86400]
    return out


def _disk(app, free_gb: Callable[[], float] | None = None) -> list[Problem]:
    cfg = getattr(app, "cfg", {}) or {}
    free_gb = free_gb or (lambda: shutil.disk_usage(Path.home()).free / 2**30)
    try:
        free = free_gb()
    except OSError:
        return []
    if free >= 8:
        return []
    files = old_files(cfg)
    size = sum(f.stat().st_size for f in files) / 2**20

    def apply() -> str:
        gone = 0
        for f in files:
            try:
                f.unlink()
                gone += 1
            except OSError:
                pass
        subprocess.run([sys.executable, "-m", "pip", "cache", "purge"], capture_output=True, timeout=120)
        return (f"deleted {gone} of my own old screenshots and reports ({size:.0f} MB) and cleared my download cache; "
                f"{free_gb():.1f} GB is free now")

    return [Problem("disk.low", "Disk", f"only {free:.1f} GB is free on this computer",
                    fix=f"delete my OWN old screenshots and reports (older than {OLD_DAYS} days, {len(files)} file(s)) "
                        "and clear my download cache; none of your files",
                    you="if it's still low: tell me which big files or apps of yours to remove",
                    apply=apply, still=lambda: free_gb() < 3, safe=True)]


def _browser_needed(app) -> str:
    """One of Tony's own background jobs needs his Edge window right now: -> what, in words ('' = none)."""
    mem = getattr(app, "memory", None)
    try:
        from jarvis import watchers
        if any(w.get("status") == "active" for w in watchers.load(mem)):
            return "a page you asked me to watch"
    except Exception:
        pass
    try:
        import json
        if json.loads(mem.kv_get("blog:share_retry", "[]") or "[]"):
            return "a Facebook/X share waiting to be retried"
    except Exception:
        pass
    return ""


def _browser(app, ctx) -> list[Problem]:
    cfg = getattr(app, "cfg", {}) or {}
    bc = cfg.get("browser") or {}
    if str(bc.get("mode", "private")) != "edge":
        return []
    from jarvis.integrations import browser as br
    win = br.window_settings(bc)                      # Edge, or Chrome once Tony has moved to it
    name, port = win["name"], win["port"]
    if br.debug_port_up(port):
        b = getattr(ctx, "_browser", None)
        if b is None or not getattr(b, "stuck", ""):
            return []

        def restart() -> str:              # it answers on its port but won't let Tony connect: restart it
            did = b.restart_window(force=True)
            b.on_page(lambda page: page.url)
            b.stuck = ""
            return (did or "reconnected") + "; it answers again"

        return [Problem("browser.stuck", "Browser", f"my {name} window is open but won't let me connect ({b.stuck[:140]})",
                        fix=f"restart my own {name} window (only the one running my profile; your sign-ins and its "
                            "tabs come back) and clear my stuck connections", apply=restart,
                        still=lambda: bool(b.stuck), safe=True)]

    def apply() -> str:
        exe = br.browser_exe(win["app"], win["exe"])
        if not exe:
            raise RuntimeError(("Google Chrome" if win["app"] == "chrome" else "Microsoft Edge")
                               + " isn't installed where I can find it")
        br.launch_edge(exe, port, win["profile"], name=name)
        b = getattr(ctx, "_browser", None)
        if b is not None:
            b.reset()
        for _ in range(20):
            if br.debug_port_up(port):
                return f"opened my {name} window again (same sign-ins)"
            time.sleep(0.5)
        raise RuntimeError(f"{name} started but I still can't connect to it")

    needed = _browser_needed(app)                     # the user may have closed it on purpose: reopen it
    return [Problem("browser.edge_closed", "Browser", f"my {name} window is closed, so I can't work on web pages"
                    + (f" (and {needed} needs it)" if needed else ""), safe=bool(needed),
                    fix=f"open my {name} window again (your sign-ins are kept)", apply=apply,
                    still=lambda: not br.debug_port_up(port))]


def _is_blogger_editor(url: str, title: str = "") -> bool:
    return "blogger.com" in (url or "") and bool(re.search(r"/(post|page)/(edit|create|new)\b", url or "", re.I))


def _leftover_tabs(app, ctx) -> list[Problem]:
    """Blogger post-editor tabs left open in Tony's Edge window (an earlier version of 'learn my Blogger' opened each
    post's editor in its own tab)."""
    bc = (getattr(app, "cfg", {}) or {}).get("browser") or {}
    if str(bc.get("mode", "private")) != "edge":
        return []
    from jarvis.integrations import browser as br
    if not br.debug_port_up(int(bc.get("debug_port", 9222))):
        return []
    b = br.get_browser(ctx)

    def editors() -> list[dict]:
        return [t for t in b.tabs() if _is_blogger_editor(t.get("url", ""), t.get("title", ""))]

    found = editors()
    if len(found) < 3:
        return []

    def apply() -> str:
        closed = b.close_tabs(_is_blogger_editor)
        return f"closed {len(closed)} Blogger post-editor tab(s); every other tab is untouched"

    return [Problem("browser.editor_tabs", "Browser",
                    f"{len(found)} Blogger post-editor tabs are open in my Edge window (I opened them myself by "
                    "mistake when I studied your Blogger)",
                    fix=f"close those {len(found)} post-editor tabs and nothing else (if you are writing a post in one "
                        "of them right now, say no)",
                    apply=apply, still=lambda: len(editors()) >= 3)]


DRAFT_IDLE_MINUTES = 60          # a draft touched more recently than this may be being written: never deleted


def cleaner_log_path() -> Path:
    """Every draft Tony deletes by himself is written here (title, id, why), so it can be checked afterwards."""
    from jarvis.logfile import log_path
    return log_path().parent / "draft_cleaner.log"


def _cleaner_log(lines: list[str]) -> None:
    try:
        path = cleaner_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as f:
            f.writelines(f"{stamp} {line}\n" for line in lines)
    except OSError:
        log.warning("couldn't write the draft cleaner log", exc_info=True)


def _idle(it: dict, now=None) -> bool:
    import datetime as _dt
    ts = (it.get("updated") or it.get("published") or "").strip()
    if not ts:
        return True
    try:
        when = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.timezone.utc)
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return when <= now - _dt.timedelta(minutes=DRAFT_IDLE_MINUTES)


def _blogger_drafts(ctx) -> list[dict]:
    """Every draft in Blogger, not just the first page (a busy blog has hundreds)."""
    from jarvis.skills.blog import blogger_request
    items: list[dict] = []
    params = {"status": "draft", "view": "ADMIN", "fetchBodies": "true", "maxResults": 50}
    for _ in range(20):
        res = blogger_request(ctx, "GET", "/posts", params=params)
        items += res.get("items") or []
        if not res.get("nextPageToken"):
            break
        params = {**params, "pageToken": res["nextPageToken"]}
    return items


def _my_draft_ids(ctx) -> set[str]:
    """Blogger ids of the drafts Tony's own records still point at (wanted: never deleted as strays)."""
    from jarvis.memory.personal import personal
    return {str(p.get("remote_id")) for p in personal(ctx.memory).blog_posts("", limit=2000)
            if p.get("remote_id") and p.get("status") not in ("discarded", "replaced")}


def _title(it: dict) -> str:
    return re.sub(r"\s+", " ", it.get("title") or "").strip().lower()


def _body(it: dict) -> str:
    return re.sub(r"<[^>]+>|&nbsp;|\s+", "", it.get("content") or "")


def _empty_ones(items: list[dict], mine: set[str]) -> list[dict]:
    return [it for it in items if _title(it) in ("", "(untitled)", "untitled") and not _body(it)
            and str(it.get("id")) not in mine and _idle(it)]


def _duplicate_ones(items: list[dict], mine: set[str]) -> list[dict]:
    """Extra copies of a draft: the SAME title and the SAME text as another draft (a save that went in twice). One
    copy always stays (the one Tony's records point at, else the most recently edited); a copy Tony's records point at
    is never deleted, and a group with any copy touched within the last hour is left alone (a save may be going on)."""
    groups: dict[tuple, list[dict]] = {}
    for it in items:
        t, b = _title(it), _body(it)
        if t in ("", "(untitled)", "untitled") or not b:      # empty ones are the other check's
            continue
        groups.setdefault((t, b), []).append(it)
    out: list[dict] = []
    for copies in groups.values():
        if len(copies) < 2 or not all(_idle(it) for it in copies):
            continue
        keep = sorted(copies, key=lambda it: (str(it.get("id")) in mine, it.get("updated") or ""), reverse=True)[0]
        out += [it for it in copies if it is not keep and str(it.get("id")) not in mine]
    return out


def _empty_drafts(app, ctx) -> list[Problem]:
    """Stray drafts in Blogger: empty untitled ones (a 'New post' page opened by mistake) and exact second copies of
    a draft. Checked every half hour; deleted by Tony himself (safe: nothing anyone is writing can match) and each
    deletion written to draft_cleaner.log."""
    from jarvis.skills.blog import blog_cfg, blogger_request
    if not blog_cfg(ctx).get("blogger_blog_id"):
        return []
    items, mine = _blogger_drafts(ctx), _my_draft_ids(ctx)
    found_empty, found_dupes = _empty_ones(items, mine), _duplicate_ones(items, mine)

    def delete(found: list[dict], why: str) -> int:
        gone, lines = 0, []
        try:
            for it in found:
                blogger_request(ctx, "DELETE", f"/posts/{it['id']}")
                gone += 1
                lines.append(f"deleted draft {it.get('id')} ({why}): {(it.get('title') or '(untitled)')[:120]}")
        except Exception as e:
            lines.append(f"stopped after {gone} ({why}): {type(e).__name__}: {str(e)[:200]}")
            _cleaner_log(lines)
            if not gone:
                raise
            return gone
        _cleaner_log(lines)
        return gone

    out: list[Problem] = []
    if found_empty:
        def apply_empty() -> str:
            gone = delete(found_empty, "empty, untitled")
            return f"deleted {gone} empty untitled draft(s) from Blogger (no title, no text, untouched for over an hour)"

        # safe=True: these are stray drafts Tony created by mistake, empty for over an hour — cleaned up and reported,
        # not asked about every time (nothing you're writing can match: it needs no title, no text, and an hour idle).
        out.append(Problem("blog.empty_drafts", "Blog",
                           f"{len(found_empty)} empty, untitled draft(s) are sitting in your Blogger (left by a "
                           "mis-click; no title and no text, idle over an hour)",
                           fix=f"delete those {len(found_empty)} empty drafts", apply=apply_empty,
                           still=lambda: bool(_empty_ones(_blogger_drafts(ctx), _my_draft_ids(ctx))),
                           safe=True, quiet_days=7))
    if found_dupes:
        def apply_dupes() -> str:
            gone = delete(found_dupes, "exact copy of another draft")
            return (f"deleted {gone} duplicate draft(s) from Blogger (same title and same text as another draft; "
                    "one copy of each kept)")

        out.append(Problem("blog.duplicate_drafts", "Blog",
                           f"{len(found_dupes)} draft(s) in your Blogger are exact copies of another draft (same "
                           "title, same text)",
                           fix=f"delete the {len(found_dupes)} extra copies, keeping one of each",
                           apply=apply_dupes,
                           still=lambda: bool(_duplicate_ones(_blogger_drafts(ctx), _my_draft_ids(ctx))),
                           safe=True, quiet_days=7))
    return out


def _my_skills(app, ctx) -> list[Problem]:
    """Skills Tony wrote himself that would crash or didn't load: he rewrites them himself after the user's yes."""
    from jarvis import skill_repair
    cfg = getattr(ctx, "config", None) or getattr(app, "cfg", {}) or {}
    bad = skill_repair.broken(cfg)
    if not bad or getattr(ctx, "router", None) is None or getattr(ctx, "registry", None) is None:
        return []

    def apply() -> str:
        return skill_repair.rewrite_all(ctx, skill_repair.broken(cfg))

    names = "; ".join(f"{k} ({skill_repair.short(v)})" for k, v in bad.items())
    return [Problem("skills.need_fixing", "My own skills",
                    f"{len(bad)} of the skills I wrote myself would crash when used: {names}",
                    fix=f"rewrite {'it' if len(bad) == 1 else 'them'} myself, fixing only what's broken (each one is "
                        "checked before it's installed, and the old version is kept)",
                    apply=apply, still=lambda: bool(skill_repair.broken(cfg)), safe=False)]


def clean_drafts_now(ctx) -> str:
    """The draft cleaner on demand (clean_blogger_drafts): the same rules as the half-hourly pass. -> what it did."""
    done, failed = [], []
    for p in _empty_drafts(None, ctx):
        try:
            done.append(p.apply())
        except Exception as e:
            failed.append(f"{p.id.split('.')[-1].replace('_', ' ')}: {type(e).__name__}: {str(e)[:200]}")
    if not done and not failed:
        return "No empty or duplicate drafts in Blogger right now: nothing to delete."
    did = "; ".join(done)
    return (did[:1].upper() + did[1:] + "." if done else "") + (
        (" " if done else "") + "Couldn't delete: " + "; ".join(failed) + "." if failed else "")


MISSING = re.compile(r"No module named '([A-Za-z0-9_]+)|needs? (python-docx|playwright|pillow|mss|psutil)\b|"
                     r"pip install ([A-Za-z0-9_\-]+)", re.I)
LOST_BROWSER = re.compile(r"browser connection broke|browser has been disconnected|Target (page, context or browser )?"
                          r"(has been )?closed|couldn't start the browser|reconnecting didn't fix", re.I)


PARTS_FAILED = "repair:parts_failed"
PARTS_QUIET_DAYS = 3


def _missing_parts(app) -> list[Problem]:
    """A package Tony's setup file lists isn't installed (a copy set up by hand, or an update whose install failed on
    one package), or a tool recently failed for want of one: install those, one by one, into his own Python."""
    from jarvis import parts
    from jarvis.diagnostics import ERRORS, _rows
    rows = _rows(getattr(app, "memory", None), ERRORS)[-25:]
    recent = [r for r in rows if time.time() - float(r.get("ts", 0)) < 48 * 3600]
    named = {(m.group(1) or m.group(2) or m.group(3)) for r in recent for m in [MISSING.search(r.get("error", ""))] if m}

    mem = getattr(app, "memory", None)
    needed = {parts.package_for(m) for m in named} - {None}         # a tool really failed for want of these

    def failed_lately() -> dict:
        import json
        try:
            d = json.loads(mem.kv_get(PARTS_FAILED, "{}") or "{}") if mem is not None else {}
        except Exception:
            d = {}
        return {k: v for k, v in d.items() if time.time() - float(v.get("at", 0)) < PARTS_QUIET_DAYS * 86400}

    def remember_failed(failed: dict) -> None:
        import json
        if mem is None:
            return
        d = failed_lately()
        d.update({k: {"at": time.time(), "why": v[:200]} for k, v in failed.items()})
        try:
            mem.kv_set(PARTS_FAILED, json.dumps(d))
        except Exception:
            pass

    def todo() -> list[str]:
        import importlib.util
        quiet = set(failed_lately()) - needed     # couldn't be installed here lately and nothing needs it: let it be
        specs = [x for x in parts.missing() if x not in quiet]
        for mod in named:                       # optional parts a tool asked for (voice...), if they're Tony's own
            spec = parts.package_for(mod)
            if spec and spec not in specs and importlib.util.find_spec(mod.split(".")[0]) is None \
                    and not parts.installed(parts.name_of(spec)):
                specs.append(spec)
        return specs

    specs = todo()
    if not specs:
        return []

    def apply() -> str:
        done, failed = parts.install(todo())
        remember_failed(failed)
        if failed and not done:
            raise RuntimeError("pip couldn't install " + "; ".join(f"{parts.name_of(k)}: {v[:160]}"
                                                                    for k, v in failed.items()))
        return ("installed my missing part(s): " + ", ".join(parts.name_of(x) for x in done)
                + (" (still missing: " + "; ".join(f"{parts.name_of(k)}: {v[:120]}" for k, v in failed.items()) + ")"
                   if failed else ""))

    names = ", ".join(parts.name_of(x) for x in specs)
    return [Problem("parts.missing", "My parts", f"part(s) of me aren't installed on this computer ({names})",
                    fix=f"install {names} into my own Python (only packages my own setup file lists)",
                    you="if it still fails: check the internet, then say 'fix yourself' again", apply=apply,
                    still=lambda: bool(todo()), safe=True)]


def _local_ai(app) -> list[Problem]:
    """Ollama (meaning-matching for memories and tools, and the offline back-up model) is missing, stopped, lacks
    its embedding model, or Tony switched meaning-matching off after a failure: set it all up himself."""
    from jarvis import local_ai
    cfg = getattr(app, "cfg", {}) or {}
    model = local_ai.embed_model(cfg)
    emb = getattr(app, "embedder", None)
    if not model or emb is None or getattr(emb, "backend", None) is None:
        return []
    st = local_ai.state(cfg)
    if st["running"] and st["model"] and emb.available:
        return []
    if not st["installed"]:
        what = "my local AI (Ollama) isn't installed"
    elif not st["running"]:
        what = "my local AI (Ollama) isn't running"
    elif not st["model"]:
        what = f"my local AI is missing its {model} model"
    else:
        what = "my meaning-matching switched itself off after a hiccup"
    what += ", so I find your memories and pick my tools by keywords only (less precise), with no offline back-up"
    if not st["installed"] and not local_ai.can_install():
        return [Problem("local_ai.missing", "Local AI", what,
                        you=f"install Ollama (it asks for your password): {local_ai.LINUX_INSTALL}", quiet_days=7)]
    if not st["installed"]:
        try:
            no_room = local_ai.room_to_install()
        except OSError:
            no_room = "I couldn't check the free disk space"
        if no_room:                 # never fill the disk for a nicety: Tony works fine on keywords
            return [Problem("local_ai.missing", "Local AI", what + f". I haven't installed it: {no_room}",
                            you=f"free up space (about {local_ai.INSTALL_GB + local_ai.KEEP_FREE_GB:.0f} GB free in "
                                "all), then say \u201cfix yourself\u201d", quiet_days=14)]
    steps = ([f"install Ollama (free, about {local_ai.INSTALL_GB:.0f} GB, with the computer's own app installer)"]
             if not st["installed"] else []) \
        + (["start it"] if not st["running"] else []) \
        + ([f"download its small {model} model (about 270 MB)"] if not st["model"] else []) \
        + ["switch my meaning-matching back on"]
    failed = local_ai.failed_lately(getattr(app, "memory", None))
    return [Problem("local_ai.missing", "Local AI", what, fix=", ".join(steps),
                    you="if it keeps failing: check the internet and free disk space, or install Ollama from ollama.com"
                        + (f" (last try: {failed[:160]})" if failed else ""),
                    apply=lambda: local_ai.setup(app), still=lambda: not local_ai.ready(app),
                    safe=not failed, quiet_days=3)]


def _telegram() -> list[Problem]:
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return []
    from jarvis.integrations import telegram as tg
    bot = tg.CURRENT
    if bot is None:
        return [Problem("telegram.down", "Telegram", "the Telegram link isn't running",
                        you="restart me (say 'restart yourself' on the dashboard, or close and open Tony)")]
    if not getattr(bot, "_running", False) and tg.other_owner(getattr(bot, "state_path", tg.Path("~/.jarvis/telegram.json"))):
        return []   # Tony's other window on this computer listens to it: a second listener would cut it off
    if not getattr(bot, "_running", False):
        def apply() -> str:
            bot.start()
            return "started the Telegram link again"
        return [Problem("telegram.down", "Telegram", "the Telegram link has stopped",
                        fix="start the Telegram link again", you="if it stops again: restart me",
                        apply=apply, still=lambda: not getattr(bot, "_running", False), safe=True)]
    return []


def find(app, ctx=None) -> list[Problem]:
    """Every problem Tony can see right now. A detector that breaks never hides the others."""
    if ctx is None:
        from jarvis.skills.base import SkillContext
        skills = getattr(getattr(app, "registry", None), "skills", {}) or {}
        ctx = getattr(next(iter(skills.values()), None), "ctx", None) or SkillContext(
            config=getattr(app, "cfg", {}), memory=getattr(app, "memory", None), router=getattr(app, "router", None))
    found: list[Problem] = []
    for fn in (_updates, lambda: _models(app), lambda: _credits(app), lambda: _google(app, ctx), lambda: _blog(app, ctx), lambda: _disk(app),
               lambda: _browser(app, ctx), lambda: _leftover_tabs(app, ctx), lambda: _empty_drafts(app, ctx),
               lambda: _my_skills(app, ctx),
               lambda: _missing_parts(app), lambda: _local_ai(app), _telegram):
        try:
            found += fn()
        except Exception as e:
            log.warning("repair: a check failed: %s", e)
    return found


# ---- words -----------------------------------------------------------------------------------------------------

def plan(problems: list[Problem]) -> str:
    """What Tony will do, for the approval question."""
    todo = [p for p in problems if p.fixable]
    return "\n".join(f"{i}. {p.area}: {p.fix}" for i, p in enumerate(todo, 1))


def describe(problems: list[Problem]) -> str:
    if not problems:
        return "I checked myself and found nothing that needs fixing."
    mine = [p for p in problems if p.fixable]
    yours = [p for p in problems if not p.fixable]
    out = [f"I found {len(problems)} problem(s)."]
    if mine:
        out.append(f"I can fix {len(mine)} myself:")
        out += [f"{i}. {p.area}: {p.what}. I'll {p.fix}." for i, p in enumerate(mine, 1)]
    if yours:
        out.append("Only you can fix:" if mine else "These need you:")
        out += [f"- {p.area}: {p.what}. {p.you[0].upper() + p.you[1:]}." for p in yours]
    return "\n".join(out)


def select(problems: list[Problem], which: str = "") -> list[Problem]:
    """'all' / '' -> every fixable one; else by id, area or words ('the blog one', 'updates')."""
    mine = [p for p in problems if p.fixable]
    w = (which or "").strip().lower()
    if not w or w in ("all", "everything", "them", "all of them"):
        return mine
    words = set(re.findall(r"[a-z]+", w)) - {"the", "one", "problem", "issue", "fix", "and", "my"}
    hit = [p for p in mine if p.id.lower() in w or (words & set(re.findall(r"[a-z]+", (p.id + " " + p.area).lower())))]
    return hit


def fix(problems: list[Problem], progress: Callable[[str], None] | None = None) -> list[dict]:
    """Apply each fix, then VERIFY. -> [{"problem", "ok", "did", "why"}]"""
    results = []
    for p in problems:
        if not p.fixable:
            continue
        if progress:
            progress(f"Fixing: {p.area}…")
        try:
            did = p.apply() or "done"
        except Exception as e:
            log.warning("repair %s failed: %s", p.id, e)
            results.append({"problem": p, "ok": False, "did": "", "why": str(e)[:300]})
            continue
        left = False
        if p.still is not None:
            try:
                left = bool(p.still())
            except Exception as e:
                log.warning("repair %s: couldn't verify: %s", p.id, e)
        results.append({"problem": p, "ok": not left, "did": did,
                        "why": "" if not left else (p.you or "I did it, but the problem is still there")})
    return results


def report(results: list[dict], others: list[Problem] | None = None) -> str:
    """What happened, said plainly: fixed and checked / tried but still there / needs the user."""
    if not results and not others:
        return "There was nothing to fix."
    ok = [r for r in results if r["ok"]]
    out = [f"🔧 I fixed {len(ok)} of {len(results)} problem(s), and checked each one afterwards:"] if results else []
    for r in results:
        p = r["problem"]
        if r["ok"]:
            out.append(f"✅ {p.area}: {r['did']}.")
        elif r["did"]:
            out.append(f"⚠️ {p.area}: I {r['did']}, but it isn't solved yet: {r['why']}.")
        else:
            out.append(f"❌ {p.area}: I couldn't fix it: {r['why']}.")
    need = [p for p in (others or []) if not p.fixable]
    if need:
        out.append("Still needs you:")
        out += [f"- {p.area}: {p.what}. {p.you[0].upper() + p.you[1:]}." for p in need]
    return "\n".join(out)


def hint(error: str) -> str:
    """Added to a tool's error when it's a kind Tony can repair himself, so he fixes it instead of only reporting."""
    if LOST_BROWSER.search(error or "") or MISSING.search(error or ""):
        return (" (This is a problem you can repair yourself: call fix_problems with action='fix'; it asks the user's "
                "approval itself. Then try this again and report what happened.)")
    return ""


# ---- the morning job: find, ask, fix, report ---------------------------------------------------------------------

def ask_on_telegram(text: str) -> bool | None:
    """Ask yes/no on Telegram with buttons, from a background job. None = no Telegram to ask on."""
    try:
        from jarvis.integrations import telegram as tg
        bot = tg.CURRENT
        chats = bot.chats() if bot is not None and getattr(bot, "_running", False) else []
        if not chats:
            return None
        token = bot.new_pending(chats[0], "confirm")
        bot.send(chats[0], text, buttons=[[("✅ Yes, fix them", f"c:{token}:1"), ("❌ No", f"c:{token}:0")]])
        return bool(bot.wait(token, default=False))
    except Exception:
        log.warning("repair: couldn't ask on Telegram", exc_info=True)
        return None


def offer(app, say: Callable[[str], None], ask: Callable[[str], bool | None] = ask_on_telegram,
          problems: list[Problem] | None = None) -> str:
    """Tell the user what's wrong and what Tony can fix; with their yes, fix it, verify and report back.
    -> 'nothing' | 'fixed' | 'declined' | 'told' (no way to ask: the user can say 'fix them')"""
    problems = find(app) if problems is None else problems
    if not problems:
        return "nothing"
    from jarvis import autonomy
    if autonomy.settings(getattr(app, "cfg", {}) or {})["self_repair"] == "auto":
        own = [p for p in problems if p.fixable and p.safe]
        if own:                                          # his own machinery: fixed now, reported after
            done = fix(own)
            say("🔧 I fixed these by myself (they only concern my own workings), and checked each one:\n"
                + report(done).split("\n", 1)[-1])
            problems = [p for p in problems if p not in own]
            if not problems:
                return "fixed"
    mine = [p for p in problems if p.fixable]
    text = "🩺 " + describe(problems)
    _mark_told(getattr(app, "memory", None), [p.id for p in problems])   # the half-hourly pass won't repeat it today
    if not mine:
        say(text)
        return "told"
    answer = ask(text + "\n\nShall I fix " + ("it" if len(mine) == 1 else f"these {len(mine)}")
                 + " now? I'll report back when I'm done.")
    if answer is None:                                   # nowhere to ask with a button
        say(text + "\n\nSay “fix them” and I'll do it and report back.")
        return "told"
    if not answer:
        say("Okay, I've left them as they are. Say “fix them” whenever you want me to.")
        return "declined"
    results = fix(mine)
    say(report(results, problems))
    return "fixed"


# ---- the background pass: every half hour, not only in the morning -------------------------------------------------

SEEN = "repair:seen"
MAX_AUTO_PER_DAY = 3                 # a fix that doesn't hold isn't repeated forever


def _seen(memory) -> dict:
    import json
    try:
        return json.loads(memory.kv_get(SEEN, "{}") or "{}")
    except Exception:
        return {}


def background(app, say: Callable[[str], None], now: float | None = None) -> list[str]:
    """Look for problems; fix Tony's own ones by himself (setting self_repair: auto) and report after; tell the user
    once a day about ones that need their yes. -> ids handled."""
    import json
    from jarvis import autonomy
    s = autonomy.settings(getattr(app, "cfg", {}) or {})
    mem = getattr(app, "memory", None)
    now = now or time.time()
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    seen = {k: v for k, v in _seen(mem).items() if now - float(v.get("at", 0)) < 8 * 86400}
    problems = find(app)
    handled: list[str] = []
    own = []
    for p in problems:
        rec = seen.get(p.id) or {"at": now}
        if rec.get("told") and not rec.get("told_at"):    # an older record
            rec["told_at"] = rec.get("at", now)
        if rec.get("day") != today:                      # 'three fixes a day' starts again each day
            rec["day"], rec["fixes"] = today, 0
        told_recently = now - float(rec.get("told_at", 0) or 0) < max(1, p.quiet_days) * 86400
        if p.fixable and p.safe and s["self_repair"] == "auto":
            if rec.get("fixes", 0) < MAX_AUTO_PER_DAY:
                own.append(p)
                rec["fixes"] = rec.get("fixes", 0) + 1
            elif not told_recently:
                say(f"🩺 {p.area}: {p.what}. I've fixed it {MAX_AUTO_PER_DAY} times today and it keeps coming back, "
                    "so I've stopped retrying. Say “fix them” to make me try again, or send me a problem report.")
                rec["told_at"] = now
        elif not told_recently:                          # needs their yes (or their hands): not every half hour
            say("🩺 " + describe([p]) + ("\nSay “fix them” and I'll do it and report back." if p.fixable else ""))
            rec["told_at"] = now
        rec["at"] = now
        seen[p.id] = rec
        handled.append(p.id)
    if own:
        say("🔧 I noticed and fixed these by myself (they only concern my own workings), and checked each one:\n"
            + report(fix(own)).split("\n", 1)[-1])
    try:
        mem.kv_set(SEEN, json.dumps(seen))
    except Exception:
        pass
    return handled


def _mark_told(memory, ids: list[str]) -> None:
    import json
    if memory is None or not ids:
        return
    seen = _seen(memory)
    for i in ids:
        rec = seen.get(i) or {"at": time.time(), "fixes": 0}
        rec["told_at"] = time.time()
        seen[i] = rec
    try:
        memory.kv_set(SEEN, json.dumps(seen))
    except Exception:
        pass
