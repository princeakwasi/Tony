"""The user's blog publishing plan ("one post every 3 hours, ask me before each one"), saved so Tony can't forget it.

It's a real, stored setting (kv "blog:publish_plan"), shown to the model in every turn's context and carried out by a
background loop (Runtime). Two modes:
- ask  (default): at each slot Tony offers the next draft (Telegram gets Publish + share / Skip buttons) and waits.
- auto: at each slot Tony publishes the next draft and shares it (blog_publish), then reports. Setting this needs
  the user's approval once, when the plan is saved.
Missed slots (Tony was closed) never turn into a burst: one offer/post, then the plan carries on from now.
"""
from __future__ import annotations

import datetime as dt
import json
import re

KEY = "blog:publish_plan"


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def get_plan(memory) -> dict:
    try:
        p = json.loads(memory.kv_get(KEY, "") or "{}")
    except (ValueError, AttributeError):
        return {}
    return p if isinstance(p, dict) else {}


def save_plan(memory, plan: dict) -> None:
    memory.kv_set(KEY, json.dumps(plan))


def parse_clock(text: str) -> tuple[int, int] | None:
    """'17:42', '5:42pm', '5 pm', '9am' -> (hour, minute)."""
    t = (text or "").strip().lower().replace(".", ":")
    if m := re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", t):
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if 1 <= h <= 12 and mi < 60:
            return h % 12 + (12 if m.group(3) == "pm" else 0), mi
        return None
    if m := re.fullmatch(r"([01]?\d|2[0-3])(?::([0-5]\d))?", t):
        return int(m.group(1)), int(m.group(2) or 0)
    return None


def parse_window(text: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """'07:00-22:00' / '7am to 10pm' -> ((7, 0), (22, 0)). Empty -> None (round the clock)."""
    if not (text or "").strip():
        return None
    parts = re.split(r"\s*(?:-|–|to|until)\s*", text.strip().lower(), maxsplit=1)
    if len(parts) != 2:
        raise ValueError(f"couldn't read the hours '{text}': give them like 07:00-22:00")
    a, b = parse_clock(parts[0]), parse_clock(parts[1])
    if a is None or b is None or a == b:
        raise ValueError(f"couldn't read the hours '{text}': give them like 07:00-22:00")
    return a, b


def _in_window(t: dt.datetime, win) -> bool:
    if not win:
        return True
    (ah, am), (bh, bm) = win
    m, a, b = t.hour * 60 + t.minute, ah * 60 + am, bh * 60 + bm
    return a <= m < b if a < b else (m >= a or m < b)          # 22:00-06:00 wraps past midnight


def _window(plan: dict):
    w = plan.get("hours") or ""
    try:
        return parse_window(w)
    except ValueError:
        return None


def next_slot(plan: dict, after: dt.datetime) -> dt.datetime:
    """The first slot strictly after `after`: anchor + k * every, moved to the window's start if it falls outside."""
    every = dt.timedelta(hours=float(plan["every_hours"]))
    anchor = dt.datetime.fromisoformat(plan["anchor"])
    if anchor > after:
        t = anchor
    else:
        k = int((after - anchor) / every) + 1
        t = anchor + k * every
    win = _window(plan)
    if win and not _in_window(t, win):
        (ah, am), _ = win
        start = t.replace(hour=ah, minute=am, second=0, microsecond=0)
        t = start if start > t else start + dt.timedelta(days=1)
    return t


def make_plan(every_hours: float, mode: str = "ask", start: str = "", hours: str = "",
              now: dt.datetime | None = None) -> dict:
    now = now or _now()
    every = float(every_hours)
    if not 0.25 <= every <= 24 * 7:
        raise ValueError("the gap between posts must be between 15 minutes and a week")
    if mode not in ("ask", "auto"):
        raise ValueError("mode must be 'ask' (ask before each post) or 'auto' (publish by itself)")
    parse_window(hours)                                    # validate early
    s = (start or "").strip().lower()
    if s in ("now", "right now", "immediately"):
        anchor = now
    elif s:
        hm = parse_clock(s)
        if hm is None:
            raise ValueError(f"couldn't read the start time '{start}': give it like 17:42 or 5:42pm")
        anchor = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
        if anchor < now - dt.timedelta(minutes=1):            # already past today: that time tomorrow
            anchor += dt.timedelta(days=1)
    else:
        anchor = now + dt.timedelta(hours=every)
    plan = {"every_hours": every, "mode": mode, "hours": hours.strip(), "anchor": anchor.isoformat(),
            "active": True, "created": now.isoformat(timespec="minutes"), "skipped": [], "offered": None,
            "last_run": None}
    plan["next_at"] = (anchor if anchor >= now - dt.timedelta(minutes=1) else next_slot(plan, now)).isoformat()
    return plan


def _every_words(h: float) -> str:
    if h == int(h):
        h = int(h)
        per_day = 24 / h if 24 % h == 0 else None
        return (f"one post every {h} hour{'' if h == 1 else 's'}" + (f" (up to {int(per_day)} a day)" if per_day else ""))
    return f"one post every {h * 60:.0f} minutes"


def _when(t: dt.datetime, now: dt.datetime) -> str:
    day = "today" if t.date() == now.date() else "tomorrow" if t.date() == now.date() + dt.timedelta(days=1) \
        else f"{t:%a %d %b}"
    return f"{day} at {t:%H:%M}"


def describe(plan: dict, now: dt.datetime | None = None) -> str:
    """One line for the user (and the model): the plan as saved."""
    now = now or _now()
    if not plan:
        return ""
    how = ("I ask you before each one and publish + share it only when you say yes" if plan.get("mode") != "auto"
           else "I publish the next draft and share it on Facebook and X by myself, then tell you")
    hrs = f", only between {plan['hours']}" if plan.get("hours") else ""
    if not plan.get("active"):
        return f"Your publishing plan ({_every_words(plan['every_hours'])}{hrs}; {how}) is PAUSED."
    nxt = dt.datetime.fromisoformat(plan["next_at"])
    return f"Your publishing plan: {_every_words(plan['every_hours'])}{hrs}; {how}. Next one: {_when(nxt, now)}."


def prompt_line(memory) -> str:
    plan = get_plan(memory)
    if not plan:
        return ""
    return ("\nStanding plan the user agreed (saved, carried out automatically; manage it with blog_publish_plan): "
            + describe(plan))


def status_text(ctx) -> str:
    """'When are we publishing again?': the saved plan, or plainly that there is none, and what the drip is NOT."""
    plan = get_plan(ctx.memory) if ctx.memory is not None else {}
    drip = ("(Separately, drafts written on this computer are copied INTO Blogger as private drafts at a safe pace; "
            "that never publishes anything.)")
    if not plan:
        return ("There's no publishing plan saved, so nothing gets published on its own: a post goes live only when "
                "you tell me to publish it. If I told you earlier that I'd set a schedule up, I was wrong, nothing was "
                "saved, and I'm sorry about that. Tell me the plan, for example 'one post every 3 hours, ask me "
                "before each one', and I'll save it now. " + drip)
    return describe(plan) + " " + drip


def next_draft(memory, plan: dict) -> dict | None:
    from jarvis.memory.personal import personal
    from jarvis.skills.blog import multi_story
    skipped = set(plan.get("skipped") or [])
    waiting = sorted(personal(memory).blog_posts("draft", limit=500), key=lambda p: p["id"])
    for p in waiting:
        if p["id"] not in skipped and not multi_story(p["title"]):
            return p
    return None


def note_skipped(memory, draft_id: int) -> None:
    plan = get_plan(memory)
    if plan:
        plan["skipped"] = (list(plan.get("skipped") or []) + [int(draft_id)])[-200:]
        save_plan(memory, plan)


def due(memory, now: dt.datetime | None = None) -> dict | None:
    """If a slot has come: move the plan on to the next slot (saved first, so a crash can't repeat it) and return the
    plan as it was. Missed slots collapse into this one."""
    now = now or _now()
    plan = get_plan(memory)
    if not plan or not plan.get("active") or not plan.get("next_at"):
        return None
    if now < dt.datetime.fromisoformat(plan["next_at"]):
        return None
    was = dict(plan)
    plan["next_at"] = next_slot(plan, now).isoformat()
    plan["last_run"] = now.isoformat(timespec="minutes")
    save_plan(memory, plan)
    return was


def run_slot(app, say, outputs, now: dt.datetime | None = None) -> str | None:
    """Carry out the plan if a slot has come. -> what was said (None if nothing was due)."""
    now = now or _now()
    plan = due(app.memory, now)
    if plan is None:
        return None
    current = get_plan(app.memory)
    nxt = _when(dt.datetime.fromisoformat(current["next_at"]), now)
    p = next_draft(app.memory, plan)
    if p is None:
        msg = (f"🗓 Publishing plan: it's time for the next post, but there are no drafts waiting to publish. "
               f"I'll check again {nxt}.")
        say(msg)
        return msg
    if plan.get("mode") == "auto":
        from jarvis.skills.base import SkillContext, SkillError, take_reports
        from jarvis.skills.blog import BlogPublish
        ctx = SkillContext(config=app.cfg, memory=app.memory, router=app.router)
        try:
            lock = getattr(app, "lock", None)
            if lock is not None:
                with lock:
                    out = BlogPublish(ctx).run(draft_id=p["id"])
            else:
                out = BlogPublish(ctx).run(draft_id=p["id"])
            msg = f"🗓 Publishing plan: {take_reports(out)[0]}\nNext one {nxt}."
        except SkillError as e:
            msg = (f"🗓 Publishing plan: it was time to publish draft #{p['id']} (“{p['title'][:80]}”), but it didn't "
                   f"go out: {e}. I'll try the next one {nxt}.")
        say(msg)
        return msg
    again = current.get("offered") == p["id"]
    current["offered"] = p["id"]
    save_plan(app.memory, current)
    msg = (f"🗓 Publishing plan ({_every_words(plan['every_hours'])}): it's time for the next post. "
           + (f"Draft #{p['id']} from last time is still waiting: " if again else f"Next up is draft #{p['id']}: ")
           + f"“{p['title'][:100]}”. Shall I publish it and share it on Facebook and X? Say 'publish draft "
           f"{p['id']}' (or tap ✅ on Telegram), or 'skip'. Next slot: {nxt}.")
    say(msg)
    for o in outputs:
        if getattr(o, "publish_buttons", False):
            try:
                o.blog_draft(p["id"])
            except Exception:
                pass
    return msg
