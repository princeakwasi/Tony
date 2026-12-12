"""Tony's morning brief: one message with the day's picture, built so that it always arrives.

Robust by design:
- It does not need an AI model: every section is built from Tony's own data (schedule, tasks, reminders, blog
  drafts, income) or a plain web lookup (weather, news). An AI "focus for today" line is added only if a model
  answers quickly.
- Sections run in parallel, each with its own time limit; one that fails or is slow is skipped, never the brief.
- It delivers a full text version and a short spoken version.

Used by the scheduled daily brief (runtime.py) and by the daily_briefing skill ("brief me", "good morning").
"""
from __future__ import annotations

import datetime as dt
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any, Callable

log = logging.getLogger(__name__)

DEFAULT_SECTIONS = ["weather", "schedule", "deadlines", "tasks", "reminders", "birthdays", "email", "blog", "money", "news"]
TITLES = {"weather": "🌤 Weather", "schedule": "📅 Today", "deadlines": "⏳ Deadlines this week", "tasks": "✅ Tasks",
          "reminders": "⏰ Reminders today", "birthdays": "🎂 Birthdays this week", "email": "✉️ Unread email",
          "blog": "📰 Blog", "money": "💰 Income this month", "news": "🗞 Headlines"}
SECTION_TIMEOUT = 20  # seconds, for all sections together (they run in parallel)


def _quiet(e: Exception) -> bool:
    """Errors that just mean 'not set up', which shouldn't clutter the brief."""
    msg = str(e).lower()
    return any(k in msg for k in ("not set up", "no location", "not set", "no calendar", "isn't set up"))


def _humanize_days(d: dt.date, today: dt.date) -> str:
    n = (d - today).days
    return "today" if n == 0 else "tomorrow" if n == 1 else f"in {n} days" if n > 1 else (
        "yesterday" if n == -1 else f"{-n} days ago")


def _sections(ctx, now: dt.datetime, news_count: int) -> dict[str, Callable[[], str | None]]:
    from jarvis.memory.personal import personal
    from jarvis.memory.schedule import schedule

    cfg, memory = ctx.config, ctx.memory
    today = now.date()
    end_of_day = now.replace(hour=23, minute=59, second=59)

    def weather():
        from jarvis import location as whereabouts
        if not ((cfg.get("user", {}) or {}).get("location") or whereabouts.here(cfg)):
            return None
        from jarvis.skills.weather import Weather
        out = Weather(ctx).run(days=1)
        return "\n".join([ln for ln in out.splitlines() if not ln.startswith("(")][:3])   # not the notes for the model

    def schedule_today():
        lines = [f"- {o['title']} " + ("(all day)" if o["all_day"] else f"at {o['occ_start']:%H:%M}")
                 + (f" @ {o['location']}" if o.get("location") else "")
                 for o in schedule(memory).agenda(now.replace(hour=0, minute=0), end_of_day)
                 if o["kind"] not in ("deadline", "exam")][:8]
        from jarvis.integrations import gcal
        from jarvis.skills.calendar_skill import CalendarEvents, sources
        if gcal.has_access(cfg):
            try:
                lines += ["- " + gcal.fmt(e) for e in gcal.list_events(cfg, now.replace(hour=0, minute=0), end_of_day)][:10]
            except Exception as e:
                lines.append(f"(couldn't read Google Calendar: {str(e)[:80]})")
        elif sources(cfg):
            cal = CalendarEvents(ctx).run(days=1)
            if cal and not cal.lower().startswith("no "):
                lines.append(cal)
        return "\n".join(lines) or "Nothing scheduled."

    def deadlines():
        rows = [o for o in schedule(memory).agenda(now - dt.timedelta(hours=6), now + dt.timedelta(days=7))
                if o["kind"] in ("deadline", "exam")][:6]
        return "\n".join(f"- {o['title']}: {o['occ_start']:%a %d %b}" + ("" if o["all_day"] else f" {o['occ_start']:%H:%M}")
                         + f" ({_humanize_days(o['occ_start'].date(), today)})" for o in rows) or None

    def tasks():
        open_ = personal(memory).list_tasks("open")
        overdue = [t for t in open_ if t["due"] and t["due"] < today.isoformat()]
        due_today = [t for t in open_ if t["due"] == today.isoformat()]
        high = [t for t in open_ if t["priority"] == "high" and t not in overdue + due_today][:3]
        lines = ([f"- OVERDUE: {t['title']} (was due {t['due']})" for t in overdue[:5]]
                 + [f"- Due today: {t['title']}" for t in due_today[:5]]
                 + [f"- High priority: {t['title']}" + (f" (due {t['due']})" if t["due"] else "") for t in high])
        return "\n".join(lines) or None

    def reminders():
        rows = [r for r in memory.pending_reminders() if r["due"].astimezone().date() == today][:6]
        return "\n".join(f"- {r['due'].astimezone():%H:%M} {r['text']}" for r in rows) or None

    def birthdays():
        from jarvis.skills.contacts import UpcomingBirthdays
        out = UpcomingBirthdays(ctx).run(days=7)
        return None if out.startswith("No birthdays") else out

    def email():
        if not (cfg.get("email", {}) or {}).get("address"):
            return None
        from jarvis.skills.email_skills import CheckEmail
        return CheckEmail(ctx).run(unread_only=True, max_results=5)

    def blog():
        pd = personal(memory)
        drafts = pd.blog_posts("draft", limit=200)
        if not drafts and not (cfg.get("blog", {}) or {}).get("blogger_blog_id"):
            return None
        local = [p for p in drafts if not p.get("remote_id")]
        day_ago = (now - dt.timedelta(days=1)).isoformat()
        published = [p for p in pd.blog_posts("published", limit=100) if (p["published"] or "") >= day_ago]
        lines = []
        if drafts:
            lines.append(f"- {len(drafts)} draft(s) waiting for your review" + (
                f", {len(local)} only on this computer (say 'send my drafts to Blogger')" if local else ""))
        if published:
            lines.append(f"- Published in the last day: {len(published)}")
        if not lines:
            lines.append("- No drafts waiting. Say 'draft 3 posts from today's trending topics' to start.")
        return "\n".join(lines)

    def money():
        goal = float((cfg.get("money", {}) or {}).get("monthly_income_goal") or 0)
        if goal <= 0:
            return None
        cur = (cfg.get("money", {}) or {}).get("currency", "USD")
        start = today.replace(day=1).isoformat()
        rows = personal(memory).income_between(start, today.isoformat())
        total = sum(float(r["amount"]) for r in rows if (r.get("currency") or cur) == cur)
        return f"{total:,.2f} of {goal:,.2f} {cur} ({100 * total / goal:.0f}% of your monthly goal)"

    def news():
        if news_count <= 0:
            return None
        from jarvis.skills.knowledge import News
        return News(ctx).run(max_results=news_count)

    return {"weather": weather, "schedule": schedule_today, "deadlines": deadlines, "tasks": tasks,
            "reminders": reminders, "birthdays": birthdays, "email": email, "blog": blog, "money": money, "news": news}


def _focus_line(router, facts: str, timeout: float = 15) -> str:
    """One sentence on what to focus on first, if an AI model answers quickly. Empty string otherwise."""
    if router is None or not facts.strip():
        return ""
    prompt = ("Here is the user's day. In ONE short, friendly sentence (max 25 words), say what they should focus on "
              "first and why. No preamble.\n\n" + facts[:3000])

    def ask():
        role = "utility" if getattr(router, "chains", {}).get("utility") else "chat"
        return router.chat(role, [{"role": "user", "content": prompt}], temperature=0.3, max_wait=5).content.strip()

    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(ask)
    try:
        line = fut.result(timeout=timeout)
        return line.splitlines()[0][:220] if line else ""
    except Exception as e:  # no AI right now: the brief goes out without this line
        log.info("brief focus line skipped: %s", e)
        return ""
    finally:
        pool.shutdown(wait=False)


def build_brief(ctx, now: dt.datetime | None = None, ask_plan: bool = False) -> dict[str, Any]:
    """Returns {"text": full brief, "speech": short spoken version, "sections": {name: text}}."""
    from jarvis.config import assistant_name

    now = now or dt.datetime.now().astimezone()
    cfg = ctx.config
    bcfg = cfg.get("briefing", {}) or {}
    wanted = [s for s in (bcfg.get("sections") or DEFAULT_SECTIONS) if s in TITLES]
    fns = _sections(ctx, now, int(bcfg.get("news_count", 4)))

    results: dict[str, str] = {}
    pool = ThreadPoolExecutor(max_workers=6)
    futures = {pool.submit(fns[name]): name for name in wanted}
    done, pending = wait(futures, timeout=float(bcfg.get("section_timeout", SECTION_TIMEOUT)))
    for fut in done:
        name = futures[fut]
        try:
            out = fut.result()
            if out:
                results[name] = out.strip()
        except Exception as e:
            if not _quiet(e):
                log.warning("brief section %s failed: %s", name, e)
    for fut in pending:
        log.warning("brief section %s timed out", futures[fut])
    pool.shutdown(wait=False)

    part = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"
    who = str((cfg.get("user") or {}).get("address_as") or "").strip()
    head = f"{part}{', ' + who if who else ''}! Here's your brief for {now:%A %d %B}."
    focus = ""
    if bcfg.get("focus_line", True):
        focus = _focus_line(getattr(ctx, "router", None),
                            "\n".join(results[s] for s in ("schedule", "deadlines", "tasks", "reminders") if s in results))
    body = [head] + ([f"👉 {focus}"] if focus else [])
    for name in wanted:
        if name in results:
            body.append(f"{TITLES[name]}\n{results[name]}")
    if len(body) == 1:
        body.append("Nothing on your schedule today, no deadlines this week and no tasks due.")

    plan_q = _plan_question(ctx, now) if ask_plan else ""
    if plan_q:
        body.append(plan_q)

    # short spoken version: greeting, weather headline, counts, the first deadline, the focus line
    spoken = [f"{part}{', ' + who if who else ''}."]
    if "weather" in results:
        spoken.append(results["weather"].splitlines()[0].rstrip(".") + ".")
    n_today = 0 if results.get("schedule", "Nothing scheduled.") == "Nothing scheduled." else results["schedule"].count("\n- ") + 1
    if n_today:
        spoken.append(f"You have {n_today} thing{'s' if n_today != 1 else ''} on today.")
    if "deadlines" in results:
        first = results["deadlines"].splitlines()[0].lstrip("- ")
        spoken.append(f"Next deadline: {first}.")
    if focus:
        spoken.append(focus)
    elif "tasks" in results:
        spoken.append(results["tasks"].splitlines()[0].lstrip("- ").replace("OVERDUE:", "Overdue:") + ".")
    if plan_q:
        spoken.append("What's your plan for today?")
    name = assistant_name(cfg)
    return {"text": "\n\n".join(body), "speech": " ".join(spoken), "sections": results, "from": name}


def _plan_question(ctx, now: dt.datetime) -> str:
    """Fold the daily planning question into the brief (and mark it asked, so it isn't asked again separately)."""
    planning = ctx.config.get("planning", {}) or {}
    if not planning.get("enabled", False):
        return ""
    from jarvis.memory.planning import plans
    ps = plans(ctx.memory)
    p = ps.get(now.date()) or {}
    if p.get("items") or p.get("asked_morning"):
        return ""
    ps.mark(now.date(), asked_morning=1)
    return ("📝 What's your plan for today? Tell me your top priorities and roughly how long each takes, "
            "and I'll block out your day.")
