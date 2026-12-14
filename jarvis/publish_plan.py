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


# ---- a plan agreed in conversation but never saved (the bug that made Tony "forget" it) --------------------------
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "twelve": 12, "an": 1, "a": 1}
_EVERY = re.compile(r"\bevery\s+(\d+(?:\.\d+)?|one|two|three|four|five|six|eight|twelve|an?)\s*(?:-\s*)?(hours?|hrs?|h)\b"
                    r"|\b(\d+(?:\.\d+)?|one|two|three|four|five|six|eight|twelve)[- ]hour(?:ly)?\s+intervals?\b", re.I)
_PER_DAY = re.compile(r"\b(\d{1,2}|one|two|three|four|five|six|eight|twelve)\s+(?:posts?|articles?|times)\s+"
                      r"(?:per|a|each)\s+day\b", re.I)
_ABOUT_PUBLISHING = re.compile(r"\b(publish\w*|posts?|posting|articles?)\b", re.I)
_NOT_A_PLAN = re.compile(r"\b(e\.g\.|for example|such as|no publishing plan saved|into blogger|drafts? per|"
                         r"blogger_saves|saves? per)\b|^🗓|^Saved\.|publishing plan \(", re.I)
_STOPPED = re.compile(r"\b(stop|cancel|delete|don'?t|no more|forget)\b.{0,30}\b(publishing )?(plan|schedule)\b", re.I)


def _hours_in(text: str) -> float | None:
    if m := _EVERY.search(text):
        v = m.group(1) or m.group(3)
        h = float(_NUM.get(v.lower(), v)) if not v.replace(".", "").isdigit() else float(v)
        return h if 0.25 <= h <= 168 else None
    if m := _PER_DAY.search(text):
        v = m.group(1)
        n = int(_NUM.get(v.lower(), v)) if not v.isdigit() else int(v)
        return 24 / n if 1 <= n <= 48 else None
    return None


_COMPLAINT = re.compile(r"\b(forg[eo]t\w*|remember\w*|why)\b", re.I)


def find_agreed_plan(memory, days: int = 60) -> dict | None:
    """The newest agreed schedule; a complaint ("why don't you remember publishing every 3 hours") only counts if
    nothing else says it."""
    return _find(memory, days, skip_complaints=True) or _find(memory, days, skip_complaints=False)


def _find(memory, days: int, skip_complaints: bool) -> dict | None:
    """The newest publishing schedule talked about in the conversations (the user's words or Tony's), if any:
    {"every_hours", "start", "quote", "ts", "role"}. None if none, or if the newest word on it was to stop it."""
    try:
        rows = memory.messages_containing(["hour", "a day", "per day", "plan", "schedule"])
    except Exception:
        return None
    cutoff = _now() - dt.timedelta(days=days)
    for r in rows:
        text = r.get("content") or ""
        try:
            if dt.datetime.fromisoformat(r["ts"]).astimezone() < cutoff:
                break
        except (ValueError, KeyError, TypeError):
            pass
        if r.get("role") == "user" and _STOPPED.search(text) and not _hours_in(text):
            return None
        for part in re.split(r"(?<=[.!?])\s+|\n+", text):
            if not _ABOUT_PUBLISHING.search(part) or _NOT_A_PLAN.search(part) or part.strip().endswith("?") \
                    or (skip_complaints and _COMPLAINT.search(part)):
                continue
            h = _hours_in(part)
            if h:
                clock = re.search(r"\b(?:at|from|starting(?: at)?)\s+(\d{1,2}[:.]\d{2}\s*(?:am|pm)?|\d{1,2}\s*(?:am|pm))",
                                  text, re.I)
                return {"every_hours": h, "start": clock.group(1).strip() if clock else "", "quote": part.strip()[:160],
                        "ts": r.get("ts", ""), "role": r.get("role", "")}
    return None


def recover_agreed(memory, now: dt.datetime | None = None) -> tuple[dict, dict] | None:
    """No plan saved but one was agreed in conversation: save it (ask mode: nothing is published without a yes).
    -> (plan, what was found) or None."""
    if memory is None or get_plan(memory):
        return None
    found = find_agreed_plan(memory)
    if not found:
        return None
    now = now or _now()
    plan = make_plan(found["every_hours"], "ask", "now", now=now)
    hm = parse_clock(found["start"]) if found["start"] else None
    if hm:                                        # keep the agreed rhythm (17:42, 20:42, ...) without waiting a day
        plan["anchor"] = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).isoformat()
        plan["next_at"] = next_slot(plan, now).isoformat()
    else:
        plan["next_at"] = (now + dt.timedelta(hours=found["every_hours"])).isoformat()
        plan["anchor"] = plan["next_at"]
    plan["recovered_from"] = found["ts"]
    save_plan(memory, plan)
    return plan, found


def _said_when(ts: str) -> str:
    try:
        t = dt.datetime.fromisoformat(ts).astimezone()
    except (ValueError, TypeError):
        return "earlier"
    return f"on {t:%a %d %b} at {t:%H:%M}"


def recovered_text(plan: dict, found: dict) -> str:
    who = "you said" if found.get("role") == "user" else "I told you"
    return (f"You're right, and I'm sorry: we agreed it ({who} {_said_when(found['ts'])}: “{found['quote']}”), but I "
            "never actually saved it, so it was lost when that conversation ended. That was my mistake, not yours. "
            f"I've saved it now. {describe(plan)} Say 'pause the publishing plan' or tell me a new rhythm any time.")


def recall_text(ctx) -> str:
    """'Why don't you remember the publishing plan?': the honest why, and the plan saved for real now."""
    mem = ctx.memory
    why = ("Sending drafts into Blogger is built into me and switched on in my settings, so it can't slip (it copies "
           "them in as private drafts and keeps your copies here; it never publishes anything). ")
    plan = get_plan(mem) if mem is not None else {}
    if plan:
        return why + "Your publishing plan is saved and running: " + describe(plan)
    got = recover_agreed(mem)
    if got:
        return why + "The publishing plan was different: it only lasts if I save it. " + recovered_text(*got)
    return (why + "A publishing plan only lasts if I save it, and I can't find one in our conversations or my "
            "settings, so I can't follow it. Tell me how often (e.g. every 3 hours) and whether I ask before each "
            "post, and I'll save it right away.")


def status_text(ctx) -> str:
    """'When are we publishing again?': the saved plan, or plainly that there is none, and what the drip is NOT."""
    got = recover_agreed(ctx.memory) if ctx.memory is not None else None
    if got:
        return recovered_text(*got)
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
    from jarvis.skills.blog import discard_empty_drafts, multi_story
    skipped = set(plan.get("skipped") or [])
    discard_empty_drafts(memory)                     # an empty draft is never 'next'
    waiting = sorted(personal(memory).blog_posts("draft", limit=500), key=lambda p: p["id"])
    for p in waiting:
        if p["id"] not in skipped and not multi_story(p["title"]):
            return p
    return None


def _draft_now(app) -> str:
    """No draft left at a publishing slot: write one from the trending news now. -> why not ('' when one was made)."""
    if getattr(app, "router", None) is None:
        return "my AI isn't available"
    try:
        from jarvis import daily_drafts
        from jarvis.skills.base import SkillContext
        got = daily_drafts.draft_one(SkillContext(config=app.cfg, memory=app.memory, router=app.router))
    except Exception as e:
        return str(e)[:160]
    return "" if got["ok"] else got["why"]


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
    why = ""
    if p is None:                                  # none left: write one from today's trending news, right now
        why = _draft_now(app)
        p = next_draft(app.memory, plan)
    if p is None:
        msg = (f"🗓 Publishing plan: it's time for the next post, but there are no drafts waiting to publish, and I "
               f"couldn't write one just now ({why}). I'll try again {nxt}.")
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
