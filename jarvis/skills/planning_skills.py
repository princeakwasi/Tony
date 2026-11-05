"""Daily planning ritual: the user says what they want to get done, Jarvis time-blocks it around fixed
commitments, nudges them through the day, and reviews it with them in the evening (carrying over the rest)."""
from __future__ import annotations

import datetime as dt
import re

from jarvis.llm.embed import stems
from jarvis.memory.extractor import parse_json_object
from jarvis.memory.personal import personal
from jarvis.memory.planning import plans
from jarvis.memory.schedule import FLEXIBLE, POINT_IN_TIME, schedule
from jarvis.planner import Item, place

from .base import Skill, SkillError

PARSE_PROMPT = """Turn the user's plan for today into JSON. Today is {today}; it is now {now}.
{{"items": [{{"title": "short action", "minutes": 60, "priority": 1, "at": "HH:MM or null"}}]}}
- One item per thing they want to do. Don't invent items they didn't mention.
- minutes: their estimate if given, otherwise a realistic one (15-240).
- priority 1-5 (1 = most important): use what they said ("first", "must", "most important") and their order.
- at: only if they gave a specific time for it.

Already fixed today (don't include these unless they mention them again): {fixed}

User's plan: {plan}"""


def _cfg(ctx) -> dict:
    return {"day_start": "08:00", "day_end": "21:00", "block_reminders": True, **ctx.config.get("planning", {})}


def _bounds(ctx, day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    tz = dt.datetime.now().astimezone().tzinfo
    c = _cfg(ctx)
    return (dt.datetime.combine(day, dt.time.fromisoformat(c["day_start"]), tzinfo=tz),
            dt.datetime.combine(day, dt.time.fromisoformat(c["day_end"]), tzinfo=tz))


def _fixed_today(ctx, day: dt.date) -> list[tuple[dt.datetime, dt.datetime, str]]:
    lo, hi = _bounds(ctx, day)
    lo = lo.replace(hour=0, minute=0)
    hi = hi.replace(hour=23, minute=59)
    busy = [(o["occ_start"], o["occ_end"], o["title"]) for o in schedule(ctx.memory).agenda(lo, hi)
            if o["kind"] not in POINT_IN_TIME | FLEXIBLE and not o["all_day"] and o["occ_end"] > o["occ_start"]]
    try:
        from .calendar_skill import events_between, load_ics, sources
        for src in sources(ctx.config):
            for e in events_between(load_ics(src), lo, hi):
                if not e["all_day"]:
                    busy.append((e["start"], e["end"] or e["start"] + dt.timedelta(hours=1), e["title"]))
    except Exception:
        pass
    return sorted(busy)


def _heuristic_items(plan: str) -> list[dict]:
    parts = [p.strip(" .") for p in re.split(r"[\n;,]|\band then\b|\bthen\b|\band\b", plan) if p.strip(" .")]
    return [{"title": p[:80], "minutes": 60, "priority": min(i + 1, 5), "at": None} for i, p in enumerate(parts[:10])]


def fmt_plan(items: list[dict]) -> str:
    lines = []
    for i, it in enumerate(items, 1):
        mark = {"done": "✓", "skipped": "✗", "carried": "→"}.get(it.get("status", ""), " ")
        when = f"{it['start'][11:16]}-{it['end'][11:16]}" if it.get("start") else "  unscheduled"
        lines.append(f"{mark} {i}. {when}  {it['title']}" + (" (your time)" if it.get("fixed") else ""))
    return "\n".join(lines)


class PlanMyDay(Skill):
    name = "plan_my_day"
    description = ("Turn what the user wants to get done today into a time-blocked plan around their fixed commitments "
                   "(classes, meetings, shifts), most important first, with breaks. Use when the user tells you their plan, "
                   "priorities or to-dos for today (or tomorrow), including in reply to 'what's your plan for today?'. "
                   "Calling it again replaces the plan.")
    keywords = "plan my day today priorities agenda to do focus organise organize time block schedule my day morning"
    parameters = {
        "type": "object",
        "properties": {
            "plan": {"type": "string", "description": "the user's own words about what they want to do"},
            "day": {"type": "string", "enum": ["today", "tomorrow"], "default": "today"},
        },
        "required": ["plan"],
    }

    def run(self, plan: str, day: str = "today") -> str:
        d = dt.date.today() + dt.timedelta(days=1 if day == "tomorrow" else 0)
        now = dt.datetime.now().astimezone()
        st, ps = schedule(self.ctx.memory), plans(self.ctx.memory)
        # replace any previous plan for that day
        old = ps.get(d)
        for it in (old or {}).get("items", []):
            if it.get("schedule_id"):
                st.delete(it["schedule_id"])
        fixed = _fixed_today(self.ctx, d)
        raw_items = None
        router = self.ctx.router
        if router is not None and router.chains.get("chat"):
            fixed_txt = "; ".join(f"{t} {s:%H:%M}-{e:%H:%M}" for s, e, t in fixed) or "nothing"
            try:
                msg = router.chat("chat", [{"role": "user", "content": PARSE_PROMPT.format(
                    today=d.strftime("%A %d %B"), now=now.strftime("%H:%M"), fixed=fixed_txt, plan=plan)}],
                    temperature=0.1, json_mode=True)
                raw_items = (parse_json_object(msg.content) or {}).get("items")
            except Exception:
                raw_items = None
        raw_items = [i for i in (raw_items or _heuristic_items(plan)) if isinstance(i, dict) and i.get("title")]
        if not raw_items:
            raise SkillError("couldn't find any tasks in that plan; ask the user what they want to get done")
        tz = now.tzinfo
        items = []
        for n, r in enumerate(raw_items[:12]):
            at = None
            if isinstance(r.get("at"), str) and re.fullmatch(r"\d{1,2}:\d{2}", r["at"].strip()):
                h, m = map(int, r["at"].strip().split(":"))
                at = dt.datetime.combine(d, dt.time(h % 24, m), tzinfo=tz)
            try:
                minutes = max(10, min(int(r.get("minutes") or 60), 480))
                prio = max(1, min(int(r.get("priority") or 3), 5))
            except (TypeError, ValueError):
                minutes, prio = 60, 3
            items.append(Item(str(r["title"])[:100], minutes, prio, at, n))
        lo, hi = _bounds(self.ctx, d)
        res = place(items, fixed, lo, hi, now=now)
        stored = []
        remind = [5] if _cfg(self.ctx)["block_reminders"] else []
        for p in res.placed:
            sid = st.add(p["title"], p["start"], "plan", p["end"], remind=remind, source="plan")
            stored.append({"title": p["title"], "start": p["start"].isoformat(timespec="minutes"),
                           "end": p["end"].isoformat(timespec="minutes"), "priority": p["priority"],
                           "fixed": p["fixed"], "schedule_id": sid, "status": "planned"})
        for u in res.unplaced:
            stored.append({"title": u.title, "start": None, "end": None, "priority": u.priority, "fixed": False,
                           "schedule_id": None, "status": "planned", "minutes": u.minutes})
        ps.save_plan(d, plan, stored)
        ps.mark(d, asked_morning=1)
        out = [f"Plan for {d:%A %d %B}:"]
        timeline = sorted([(s, f"   {s:%H:%M}-{e:%H:%M}  [fixed] {t}") for s, e, t in fixed if lo <= s < hi]
                          + [(dt.datetime.fromisoformat(i["start"]), None) for i in stored if i["start"]], key=lambda x: x[0])
        plan_lines = iter(fmt_plan([i for i in stored if i["start"]]).splitlines())
        for _, fixed_line in timeline:
            out.append(fixed_line if fixed_line else next(plan_lines))
        if res.unplaced:
            out.append("Didn't fit today: " + ", ".join(f"{u.title} (~{u.minutes} min)" for u in res.unplaced)
                       + ". Suggest moving these to tomorrow or trimming something.")
        if res.clashes:
            out.append("CLASH: " + "; ".join(res.clashes) + ". Ask the user how to resolve it.")
        if remind:
            out.append("I'll nudge them 5 minutes before each block.")
        out.append("Show the plan briefly and ask if they want to change anything (one question).")
        return "\n".join(out)


class ShowDayPlan(Skill):
    name = "show_day_plan"
    description = "Show the user's plan for today (or another day) with what's done, skipped or still to do."
    keywords = "my plan today show plan what was I doing next block progress"
    parameters = {"type": "object", "properties": {"day": {"type": "string", "enum": ["today", "yesterday", "tomorrow"], "default": "today"}}}

    def run(self, day: str = "today") -> str:
        d = dt.date.today() + dt.timedelta(days={"today": 0, "yesterday": -1, "tomorrow": 1}[day])
        p = plans(self.ctx.memory).get(d)
        if not p or not p["items"]:
            return f"No plan for {d:%A %d %B} yet. Ask the user what they want to get done."
        now = dt.datetime.now().astimezone()
        nxt = next((i for i in p["items"] if i.get("start") and dt.datetime.fromisoformat(i["end"]) > now
                    and i.get("status") == "planned"), None)
        return (f"Plan for {d:%A %d %B}:\n{fmt_plan(p['items'])}"
                + (f"\nNow/next: {nxt['title']} at {nxt['start'][11:16]}" if nxt and d == now.date() else "")
                + (f"\nReviewed: {p['review']}" if p["reviewed"] and p["review"] else ""))


class ReviewMyDay(Skill):
    name = "review_my_day"
    description = ("Record how the user's day went against their plan: which numbered items they finished; unfinished ones "
                   "carry over to tomorrow as tasks unless they choose to drop them. Use after asking 'how did today go?'.")
    keywords = "review day how did today go done finished completed carry over evening reflection accomplished"
    parameters = {
        "type": "object",
        "properties": {
            "done": {"type": "array", "items": {"type": "integer", "minimum": 1}, "description": "plan item numbers finished"},
            "drop": {"type": "array", "items": {"type": "integer", "minimum": 1}, "description": "unfinished items not to carry over"},
            "notes": {"type": "string", "default": "", "description": "anything the user said about the day"},
            "day": {"type": "string", "enum": ["today", "yesterday"], "default": "today"},
        },
        "required": ["done"],
    }

    def run(self, done: list[int], drop: list[int] | None = None, notes: str = "", day: str = "today") -> str:
        d = dt.date.today() - dt.timedelta(days=1 if day == "yesterday" else 0)
        ps, pd = plans(self.ctx.memory), personal(self.ctx.memory)
        p = ps.get(d)
        if not p or not p["items"]:
            raise SkillError(f"there's no plan for {d:%A} to review")
        n = len(p["items"])
        bad = [i for i in [*done, *(drop or [])] if not 1 <= i <= n]
        if bad:
            raise SkillError(f"plan has items 1-{n}; got {bad}")
        open_tasks = pd.list_tasks("open")
        tomorrow = (d + dt.timedelta(days=1)).isoformat()
        finished, carried, dropped = [], [], []
        for idx, it in enumerate(p["items"], 1):
            t_stems = stems(it["title"])
            match = next((t for t in open_tasks if t_stems and len(t_stems & stems(t["title"])) / len(t_stems | stems(t["title"])) >= 0.5), None)
            if idx in done:
                it["status"] = "done"
                finished.append(it["title"])
                if match:
                    pd.complete_task(match["id"])
            elif idx in (drop or []):
                it["status"] = "skipped"
                dropped.append(it["title"])
            else:
                it["status"] = "carried"
                carried.append(it["title"])
                if match:
                    pd.update_task(match["id"], due=tomorrow)
                else:
                    pd.add_task(it["title"], due=tomorrow, priority="high" if it.get("priority", 3) <= 2 else "normal",
                                notes=f"carried over from {d:%a %d %b}")
        ps.set_items(d, p["items"])
        ps.mark(d, reviewed=1, asked_evening=1, review=notes[:500])
        streak = ps.streak(dt.date.today())
        pct = round(100 * len(finished) / n)
        out = [f"Day reviewed: {len(finished)}/{n} done ({pct}%)."]
        if finished:
            out.append("Done: " + ", ".join(finished))
        if carried:
            out.append("Carried to tomorrow as tasks: " + ", ".join(carried))
        if dropped:
            out.append("Dropped: " + ", ".join(dropped))
        if streak >= 2:
            out.append(f"Planning streak: {streak} days.")
        out.append("Respond like a coach: acknowledge what got done, one honest observation if a pattern shows "
                   "(e.g. estimates too optimistic), and ask whether to plan tomorrow now.")
        return "\n".join(out)
