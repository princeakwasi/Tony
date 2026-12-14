"""The user's standing order: fetch the day's trending news and draft N posts EVERY DAY (12 by default), so there is
always news to publish. Each draft is saved in the Blogger folder and copied into Blogger as a private draft by the
drip (Runtime._start_blog_drip); nothing is published.

It used to depend on blog.daily_draft_time, which was empty (off) unless set by hand, and wrote 1 draft a day. Tony
had no way to save the order when the user gave it, so he agreed and then didn't do it. Now it's a real setting
(blog.daily_drafts / drafts_per_day / daily_draft_hours, changed with the blog_daily_drafts skill), on by default,
and the drafts are spread over the day: fresher news, no burst on the AI or on Blogger, and catching up by itself
when Tony starts late."""
from __future__ import annotations

import datetime as dt
import json
import logging

log = logging.getLogger(__name__)

STATE = "blog:daily_drafts_state"
DEFAULT_COUNT = 12       # the user's choice: a few more than a day's publishing, within Blogger's pace
DEFAULT_HOURS = "06:00-21:00"
GAP = 120              # at least 2 minutes between drafts, even when catching up
BACKOFF = 1800         # nothing could be drafted (offline, sources unreadable): try again in 30 minutes
TRIES_PER_GO = 3       # topics tried in one go before waiting (one unreadable story mustn't hold up the rest)
MAX_PER_DAY = 30


def _on(v) -> bool:
    return v is True or str(v).strip().lower() in ("true", "yes", "1", "on")


def _window(hours: str):
    from jarvis.publish_plan import parse_window
    try:
        return parse_window(hours) or parse_window(DEFAULT_HOURS)
    except ValueError:
        return parse_window(DEFAULT_HOURS)


def settings(cfg: dict | None) -> dict:
    b = (cfg or {}).get("blog") or {}
    try:
        count = max(0, min(MAX_PER_DAY, int(b.get("drafts_per_day", DEFAULT_COUNT) or 0)))
    except (TypeError, ValueError):
        count = DEFAULT_COUNT
    hours = str(b.get("daily_draft_hours") or "").strip()
    if not hours and str(b.get("daily_draft_time") or "").strip():       # the older setting: a start time only
        hours = f"{str(b['daily_draft_time']).strip()}-{DEFAULT_HOURS.split('-')[1]}"
    hours = hours or DEFAULT_HOURS
    return {"on": _on(b.get("daily_drafts", True)) and count > 0, "count": count, "hours": hours}


def _span(s: dict, day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    (ah, am), (bh, bm) = _window(s["hours"])
    start = dt.datetime.combine(day, dt.time(ah, am))
    end = dt.datetime.combine(day, dt.time(bh, bm))
    return start, end if end > start else end + dt.timedelta(days=1)


def target_by(s: dict, now: dt.datetime) -> int:
    """How many of today's drafts should be written by `now`: spread evenly over the hours, the first at the start."""
    start, end = _span(s, now.date())
    if now < start:
        return 0
    if now >= end:
        return s["count"]
    return min(s["count"], int(s["count"] * (now - start) / (end - start)) + 1)


def made_today(memory, day: dt.date) -> int:
    """Drafts written today (whatever asked for them: this order, the user, a redraft)."""
    from jarvis.memory.personal import personal
    d = day.isoformat()
    return sum(1 for p in personal(memory).blog_posts(limit=300) if str(p.get("created") or "")[:10] == d)


def _state(memory, day: str) -> dict:
    try:
        st = json.loads(memory.kv_get(STATE, "") or "{}")
    except (ValueError, AttributeError):
        st = {}
    if not isinstance(st, dict) or st.get("date") != day:
        st = {"date": day, "tried": [], "until": 0.0, "last": 0.0, "told": False, "done_told": False}
    return st


def _save_state(memory, st: dict) -> None:
    st["tried"] = list(st.get("tried") or [])[-60:]
    memory.kv_set(STATE, json.dumps(st))


def draft_one(ctx, skip=()) -> dict:
    """Draft the top trending story that isn't drafted yet. -> {"ok", "line" | "why", "tried"}"""
    from jarvis.skills.base import SkillError
    from jarvis.skills.blog import (
        BlogDraftPost,
        BlogFindTopics,
        blog_cfg,
        remember_topics,
    )
    try:
        topics = BlogFindTopics(ctx).topics(blog_cfg(ctx).get("region", "both"), count=10)
    except SkillError as e:
        return {"ok": False, "why": str(e), "tried": []}
    remember_topics(ctx, topics)
    tried, why = [], "no new trending stories (everything in the news right now is already drafted)"
    for t in topics:
        if t["title"] in skip:
            continue
        if len(tried) >= TRIES_PER_GO:
            break
        try:
            out = BlogDraftPost(ctx).run(topic=t["title"])
            return {"ok": True, "line": out.splitlines()[0], "tried": tried}
        except SkillError as e:
            log.info("daily drafts: couldn't draft %r: %s", t["title"], e)
            tried.append(t["title"])
            why = str(e)[:200]
    return {"ok": False, "why": why, "tried": tried}


def tick(ctx, now: dt.datetime | None = None, say=None) -> str | None:
    """Called every minute: write the next draft if today's order is behind. -> the draft's line, or None."""
    s = settings(ctx.config)
    if not s["on"] or getattr(ctx, "memory", None) is None or getattr(ctx, "router", None) is None:
        return None
    now = now or dt.datetime.now()
    st = _state(ctx.memory, now.date().isoformat())
    ts = now.timestamp()
    if ts < float(st.get("until") or 0) or ts - float(st.get("last") or 0) < GAP:
        return None
    made = made_today(ctx.memory, now.date())
    if made >= target_by(s, now):
        if made >= s["count"] and not st.get("done_told"):
            st["done_told"] = True
            _save_state(ctx.memory, st)
            if say is not None:
                say(f"📰 Today's {s['count']} news drafts are written: each is in your Blogger folder, and I copy them "
                    "into Blogger as private drafts at the safe pace (nothing is published).")
        return None
    got = draft_one(ctx, skip=st.get("tried") or [])
    st["last"] = ts
    st["tried"] = list(st.get("tried") or []) + got["tried"]
    if got["ok"]:
        st["told"] = False
        _save_state(ctx.memory, st)
        log.info("daily drafts: %s", got["line"])
        return got["line"]
    st["until"] = ts + BACKOFF
    if not st.get("told") and say is not None:
        say(f"📰 I couldn't write today's next news draft just now ({got['why']}). I'll keep trying by myself every "
            f"30 minutes; {made} of {s['count']} are written today.")
    st["told"] = True
    _save_state(ctx.memory, st)
    return None


def _when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%H:%M")


def save(ctx, per_day: int | None = None, hours: str = "", on: bool | None = None) -> list[str]:
    """Change the order (kept after a restart and an update). -> what changed, in words."""
    from jarvis.config import set_user_setting
    from jarvis.publish_plan import parse_window
    from jarvis.skills.base import SkillError
    cfg = ctx.config if ctx.config is not None else {}
    b = cfg.setdefault("blog", {})
    changed: list[str] = []
    if hours and hours.strip():
        try:
            parse_window(hours)
        except ValueError as e:
            raise SkillError(str(e)) from e
        b["daily_draft_hours"] = hours.strip()
        changed.append(("blog.daily_draft_hours", hours.strip()))
    if per_day is not None:
        n = int(per_day)
        if not 1 <= n <= MAX_PER_DAY:
            raise SkillError(f"I can draft between 1 and {MAX_PER_DAY} news posts a day")
        b["drafts_per_day"] = n
        changed.append(("blog.drafts_per_day", str(n)))
    if on is not None or per_day is not None:
        b["daily_drafts"] = bool(on) if on is not None else True        # giving a number means: do it
        changed.append(("blog.daily_drafts", "true" if b["daily_drafts"] else "false"))
    for key, value in changed:
        try:
            set_user_setting(key, value)
        except Exception:
            log.exception("couldn't save %s", key)
    return [k for k, _ in changed]


def status_text(ctx, changed: list[str] | None = None) -> str:
    from jarvis.memory.personal import personal
    from jarvis.skills.blog import save_cap
    s = settings(ctx.config)
    head = "Saved. " if changed else ""
    if not s["on"]:
        return head + ("The daily news drafting is OFF: I don't write news drafts by myself. Say how many a day "
                       "(e.g. 12) and I'll switch it back on.")
    now = dt.datetime.now()
    made = made_today(ctx.memory, now.date()) if ctx.memory is not None else 0
    waiting = len(personal(ctx.memory).blog_posts("draft", limit=500)) if ctx.memory is not None else 0
    st = _state(ctx.memory, now.date().isoformat()) if ctx.memory is not None else {}
    nxt = ""
    if made < s["count"]:
        if float(st.get("until") or 0) > now.timestamp():
            nxt = f" The last try found nothing I could draft; I try again at {_when(st['until'])}."
        elif made >= target_by(s, now):
            start, _ = _span(s, now.date())
            nxt = (f" The next one comes around {_when(start.timestamp())}." if now < start else
                   " The next one comes within the hour.")
        else:
            nxt = " The next one is being written now or in the next few minutes."
    return (head + f"Every day I fetch the trending news and write {s['count']} separate drafts, spread between "
            f"{s['hours']}, by myself. Each is saved in your Blogger folder and copied into Blogger as a private draft "
            f"(up to {save_cap(ctx)} a day, spaced out so Google never sees a burst; nothing is published). Today: "
            f"{made} of {s['count']} written.{nxt} Drafts waiting to be published right now: {waiting}.")


def prompt_line(cfg: dict | None, memory) -> str:
    """For the model's context: the order exists and runs by itself (so it never promises and forgets)."""
    s = settings(cfg)
    if not s["on"]:
        return ""
    try:
        made = made_today(memory, dt.date.today()) if memory is not None else 0
    except Exception:
        made = 0
    return (f"\nStanding order (saved, carried out automatically; manage it with blog_daily_drafts): every day I "
            f"draft {s['count']} trending news stories between {s['hours']} into the Blogger folder and Blogger; "
            f"{made} written today so far. Also automatic: the draft cleaner (clean_blogger_drafts) deletes empty and "
            f"duplicate drafts from Blogger every half hour, and the daily Blogger report (blog_daily_report) is made "
            f"every evening.")
