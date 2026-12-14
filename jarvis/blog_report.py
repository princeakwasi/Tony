"""The daily Blogger report and the draft cleaner's record.

Every evening (blog.daily_report_time, 21:30 by default: after the day's news drafts are written) Tony reads Blogger
itself, with no browser, and writes one report: drafts in Blogger and still on this computer, posts published today,
this week and in total, views today / yesterday / 7 and 30 days / all time, what the draft cleaner deleted in the last
24 hours, and the day's news drafts. Each part is read on its own, so one that fails is listed under Errors and the
rest still comes through. Saved to Documents/Tony Reports/blogger_report.txt (the newest) and, one per day, to
Documents/Tony Reports/Blogger/ (60 days kept); a short summary is sent to the user. blog_daily_report makes it on
demand.

The draft cleaner is part of self-repair: every half hour Tony deletes empty untitled drafts and exact duplicate
drafts from Blogger by himself, logging each to ~/.jarvis/logs/draft_cleaner.log; clean_blogger_drafts runs it now.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

KEEP_DAYS = 60
DEFAULT_TIME = "21:30"
LOG_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (deleted draft \S+ \(([^)]*)\).*|stopped after .*)$")


def settings(cfg: dict | None) -> dict:
    b = (cfg or {}).get("blog") or {}
    at = str(b.get("daily_report_time") or DEFAULT_TIME).strip()
    if not re.fullmatch(r"\d{1,2}:\d{2}", at):
        at = DEFAULT_TIME
    on = b.get("daily_report", True)
    on = on if isinstance(on, bool) else str(on).strip().lower() not in ("false", "off", "no", "0", "")
    return {"on": on, "time": at}


def cleaner_record(hours: float = 24, now: dt.datetime | None = None) -> dict:
    """What the draft cleaner did in the last `hours`: {"empty", "duplicate", "failed": [lines], "last": time or ""}."""
    from jarvis.repair import cleaner_log_path
    now = now or dt.datetime.now()
    out: dict = {"empty": 0, "duplicate": 0, "failed": [], "last": ""}
    try:
        lines = cleaner_log_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    since = now - dt.timedelta(hours=hours)
    for ln in lines:
        m = LOG_LINE.match(ln.strip())
        if not m:
            continue
        try:
            when = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        out["last"] = m.group(1)
        if when < since:
            continue
        if m.group(3) is None:
            out["failed"].append(m.group(2)[:200])
        elif "copy" in m.group(3):
            out["duplicate"] += 1
        else:
            out["empty"] += 1
    return out


def cleaner_line(rec: dict) -> str:
    gone = rec["empty"] + rec["duplicate"]
    text = (f"Draft cleaner (runs by itself every half hour): deleted {gone} stray draft(s) in the last 24 hours "
            f"({rec['empty']} empty, {rec['duplicate']} duplicate)." if gone else
            "Draft cleaner (runs by itself every half hour): nothing to delete in the last 24 hours.")
    if rec["failed"]:
        text += f" {len(rec['failed'])} attempt(s) failed: {rec['failed'][-1]}"
    return text


def build(ctx, now: dt.datetime | None = None) -> dict:
    """-> {"text", "summary", "errors": [..]}. Never raises for a part that fails: it goes under errors."""
    from jarvis import blog_views, daily_drafts
    from jarvis.skills.blog import blogger_draft_posts, blogger_live_posts, blogger_request, local_only_drafts
    now = now or dt.datetime.now().astimezone()
    lines: list[str] = []
    errors: list[str] = []
    short: list[str] = []

    def part(label: str, fn) -> None:
        try:
            fn()
        except Exception as e:                      # SkillError, network, a bad reply: listed, never fatal
            errors.append(f"{label}: {' '.join(str(e).split())[:240]}")

    def drafts() -> None:
        n = len(blogger_draft_posts(ctx))
        lines.append(f"Drafts in Blogger: {n}")
        short.append(f"{n} drafts in Blogger")

    def waiting() -> None:
        n = len(local_only_drafts(ctx))
        lines.append(f"Drafts still on this computer (going into Blogger by themselves): {n}")

    def published() -> None:
        day = now - dt.timedelta(hours=24)
        week = blogger_live_posts(ctx, since=now - dt.timedelta(days=7))
        today = [p for p in week if (p.get("published") or "") >= day.isoformat(timespec="seconds")]
        names = "; ".join(p["title"] for p in today[:8])
        lines.append(f"Published in the last 24 hours: {len(today)}" + (f" ({names})" if names else ""))
        lines.append(f"Published in the last 7 days: {len(week)}")
        short.append(f"{len(today)} published today")
        try:
            total = int(((blogger_request(ctx, "GET", "") or {}).get("posts") or {}).get("totalItems"))
            lines.append(f"Live posts in total: {total:,}")
        except (TypeError, ValueError):
            pass

    def views() -> None:
        text, t, total = blog_views.report(ctx)
        lines.append(f"Views: {text}")
        if t and t.get("exact"):
            short.append(f"{int(t['count']):,} views today")
        pv = blogger_request(ctx, "GET", "/pageviews", params=[("range", "7DAYS"), ("range", "30DAYS")])
        label = {"SEVEN_DAYS": "7 days", "THIRTY_DAYS": "30 days"}
        counts = {c["timeRange"]: int(c["count"]) for c in pv.get("counts", [])}
        if counts:
            lines.append("Views over " + ", ".join(f"{label.get(k, k)}: {v:,}" for k, v in counts.items()))

    def cleaner() -> None:
        rec = cleaner_record(now=now.replace(tzinfo=None))
        lines.append(cleaner_line(rec))
        errors.extend(f"draft cleaner: {f}" for f in rec["failed"])

    def news() -> None:
        s = daily_drafts.settings(ctx.config)
        if s["on"]:
            made = daily_drafts.made_today(ctx.memory, now.date())
            lines.append(f"News drafts written today: {made} of {s['count']}")
            short.append(f"{made}/{s['count']} news drafts written")

    for label, fn in (("drafts in Blogger", drafts), ("drafts on this computer", waiting),
                      ("published posts", published), ("views", views), ("draft cleaner", cleaner),
                      ("news drafts", news)):
        part(label, fn)
    head = f"Blogger report, {now:%Y-%m-%d %H:%M %Z}".rstrip()
    text = "\n".join([head, ""] + lines + ["", "Errors:\n" + "\n".join(f"- {e}" for e in errors) if errors
                                           else "Errors: none"])
    summary = ("📊 Blogger today: " + ", ".join(short) + "." if short else "📊 Blogger report") + (
        f" {len(errors)} part(s) couldn't be read ({'; '.join(e.split(':')[0] for e in errors)})." if errors else "")
    return {"text": text, "summary": summary, "errors": errors}


def folder() -> Path:
    from jarvis.skills.blog import report_folder
    return report_folder()


def save(text: str, day: dt.date | None = None, where: Path | None = None) -> Path:
    """The newest report in blogger_report.txt, and one file per day in Blogger/ (older than KEEP_DAYS removed)."""
    base = where or folder()
    day = day or dt.date.today()
    hist = base / "Blogger"
    hist.mkdir(parents=True, exist_ok=True)
    latest = base / "blogger_report.txt"
    latest.write_text(text + "\n", encoding="utf-8")
    (hist / f"blogger_report-{day.isoformat()}.txt").write_text(text + "\n", encoding="utf-8")
    cutoff = (day - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for f in hist.glob("blogger_report-*.txt"):
        if f.stem.removeprefix("blogger_report-") < cutoff:
            try:
                f.unlink()
            except OSError:
                pass
    return latest


def make(ctx) -> dict:
    """Build and save. -> build()'s dict plus "path" (or "save_error")."""
    rep = build(ctx)
    try:
        rep["path"] = str(save(rep["text"]))
    except OSError as e:
        rep["save_error"] = str(e)
    return rep


def daily(ctx, say) -> None:
    """The evening run: made, saved, and a one-line summary sent (the file has the rest)."""
    if not ((ctx.config or {}).get("blog") or {}).get("blogger_blog_id"):
        return
    rep = make(ctx)
    say(rep["summary"] + (f" Full report: {rep['path']}" if rep.get("path") else
                          f" (I couldn't save the report file: {rep.get('save_error')})"))
