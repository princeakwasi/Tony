from __future__ import annotations

import datetime as dt

from .base import Skill, SkillError

FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%H:%M")


def parse_when(in_minutes: float | None, at: str | None, now: dt.datetime | None = None) -> dt.datetime:
    now = now or dt.datetime.now().astimezone()
    if in_minutes is not None:
        if in_minutes <= 0:
            raise SkillError("in_minutes must be positive")
        return now + dt.timedelta(minutes=in_minutes)
    if not at:
        raise SkillError("give either in_minutes or at")
    at = at.strip()
    try:
        d = dt.datetime.fromisoformat(at)
        return d.astimezone() if d.tzinfo else d.replace(tzinfo=now.tzinfo)
    except ValueError:
        pass
    for fmt in FORMATS:
        try:
            d = dt.datetime.strptime(at, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":  # time only: today, or tomorrow if already past
            d = now.replace(hour=d.hour, minute=d.minute, second=0, microsecond=0)
            return d if d > now else d + dt.timedelta(days=1)
        return d.replace(tzinfo=now.tzinfo)
    from jarvis.timeparse import TimeParseError, parse_when as natural
    try:  # "friday 5pm", "tomorrow at 9", "tonight"
        w = natural(at, now)
        return w.at if w.has_time else w.at.replace(hour=9, minute=0)
    except TimeParseError:
        raise SkillError(f"can't read time '{at}'; use 'YYYY-MM-DD HH:MM' or in_minutes") from None


def fmt_due(d: dt.datetime) -> str:
    today = dt.datetime.now().astimezone().date()
    day = "today" if d.date() == today else "tomorrow" if d.date() == today + dt.timedelta(days=1) else f"{d:%a %d %b}"
    return f"{day} at {d:%H:%M}"


CALL_MARK = "📞"      # a reminder starting with this rings the user on Telegram


class SetReminder(Skill):
    name = "set_reminder"
    keywords = "remind timer alarm alert later minutes hours"
    description = ("Set a reminder or timer that alerts the user later. Use in_minutes for relative times "
                   "('in 20 minutes' -> 20, 'in 2 hours' -> 120) or at for clock times ('YYYY-MM-DD HH:MM', 'HH:MM', 'friday 5pm', 'tomorrow at 9').")
    parameters = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "what to remind about"},
            "in_minutes": {"type": "number"},
            "at": {"type": "string"},
            "call": {"type": "boolean", "default": False,
                     "description": "ring the user on Telegram when it's time ('call me to remind me...')"},
        },
        "required": ["text"],
    }

    def run(self, text: str, in_minutes: float | None = None, at: str | None = None, call: bool = False) -> str:
        due = parse_when(in_minutes, at)
        if due < dt.datetime.now().astimezone():
            raise SkillError(f"{due:%Y-%m-%d %H:%M} is in the past")
        text = text.strip().removeprefix(CALL_MARK).strip()
        rid = self.ctx.memory.add_reminder(f"{CALL_MARK} {text}" if call else text, due)
        note = ""
        if call:
            from jarvis.integrations import phone_call
            note = (" I'll call you on Telegram then." if phone_call.ready(self.ctx.config or {}) else
                    " (Calls aren't set up yet, so I'll send a loud message instead: say 'set up calls' to get a real "
                    "call.)")
        return f"Reminder #{rid} set for {fmt_due(due)}: {text}.{note}"


class ListReminders(Skill):
    name = "list_reminders"
    keywords = "what reminders do i have show my reminders upcoming alarms timers alerts pending"
    description = "List the user's upcoming reminders and timers."
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        rs = self.ctx.memory.pending_reminders()
        return "\n".join(f"#{r['id']} {fmt_due(r['due'])}: {r['text']}" for r in rs) or "No upcoming reminders."


class CancelReminder(Skill):
    name = "cancel_reminder"
    description = "Cancel an upcoming reminder or timer by its number."
    parameters = {"type": "object", "properties": {"reminder_id": {"type": "integer"}}, "required": ["reminder_id"]}

    def run(self, reminder_id: int) -> str:
        if not self.ctx.memory.complete_reminder(reminder_id):
            raise SkillError(f"no pending reminder #{reminder_id}")
        return f"Cancelled reminder #{reminder_id}."
