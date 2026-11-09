"""Tony as a companion, not just a command runner: everyday check-ins ("How's your day going?", "How was your
day?"), getting-to-know-you questions he asks now and then, and a hello after a few quiet days.

Everything here is rate-limited so it never nags: a daily cap, quiet hours, no question while you're mid-conversation,
and each getting-to-know-you topic asked once (skipped if Tony already knows about it). Your answers are learned by
the normal memory pipeline, so Tony keeps knowing you better.
"""
from __future__ import annotations

import datetime as dt
import random
import re

# (topic, question, words that mean Tony already knows about it)
TOPICS: list[tuple[str, str, tuple[str, ...]]] = [
    ("call_me", "By the way, what would you like me to call you?",
     ("call me", "calls himself", "goes by", "prefers to be called", "user's name", "name is")),
    ("work", "I'd like to understand your days better. What do you do day to day: work, study, business, or a mix?",
     ("works as", "work as", "job", "student", "studies", "studying", "business", "employed", "career")),
    ("goal", "What's the one thing you most want to get done this month?",
     ("goal", "this month", "wants to achieve", "aims to")),
    ("people", "Who are the important people in your life I should know about? Family, close friends. "
               "If you tell me their birthdays, I'll remind you.",
     ("wife", "husband", "mother", "mum", "father", "dad", "sister", "brother", "son", "daughter", "girlfriend",
      "boyfriend", "friend", "birthday")),
    ("routine", "What time do you usually start your day, and when do you like to wind down?",
     ("wakes up", "wake up", "goes to bed", "sleeps at", "starts the day", "routine")),
    ("habits", "Is there a habit you're trying to build, like exercise, reading or sleeping earlier? I can check in on it.",
     ("exercise", "gym", "workout", "running", "habit", "reading")),
    ("fun", "What do you enjoy when you're not working? Football, music, films, something else?",
     ("football", "music", "film", "movie", "hobby", "fan of", "enjoys", "likes to")),
    ("food", "Random question: what's your favourite food?",
     ("favourite food", "favorite food", "likes to eat", "loves eating")),
    ("blog", "How do you feel the blog is going? Want me to focus on anything, like more posts, other topics or more readers?",
     ("blog goal", "blog strategy")),
    ("style", "How do you like me to talk to you: short and straight to the point, or more chatty?",
     ("prefers short", "prefers concise", "prefers chatty", "prefers detailed", "talk style")),
]

DEFAULTS = {"enabled": True, "max_per_day": 3, "quiet_start": "21:30", "quiet_end": "08:00",
            "midday_checkin": True, "evening_checkin": True, "getting_to_know": True, "missed_you_days": 3}


def _t(s: str) -> dt.time:
    return dt.time.fromisoformat(str(s))


class Companion:
    def __init__(self, memory, config: dict | None = None):
        self.memory = memory
        cfg = config or {}
        self.c = {**DEFAULTS, **(cfg.get("companion") or {})}
        self.evening = _t((cfg.get("planning") or {}).get("evening_time", "20:30"))
        self.address_as = str((cfg.get("user") or {}).get("address_as") or "").strip()

    # ---- bookkeeping -------------------------------------------------------------
    def _k(self, name: str, day: dt.date) -> str:
        return f"companion:{name}:{day.isoformat()}"

    def _done(self, name: str, day: dt.date) -> bool:
        return bool(self.memory.kv_get(self._k(name, day)))

    def _mark(self, name: str, now: dt.datetime) -> None:
        day = now.date()
        self.memory.kv_set(self._k(name, day), "1")
        n = int(self.memory.kv_get(self._k("count", day)) or 0)
        self.memory.kv_set(self._k("count", day), str(n + 1))
        self.memory.kv_set("companion:last", now.isoformat(timespec="seconds"))

    def _quiet(self, now: dt.datetime) -> bool:
        a, b, t = _t(self.c["quiet_start"]), _t(self.c["quiet_end"]), now.time()
        return (t >= a or t < b) if a > b else (a <= t < b)

    def _known(self, words: tuple[str, ...]) -> bool:
        facts = " ".join(f["text"].lower() for f in self.memory.list_facts())
        return any(re.search(r"\b" + re.escape(w) + r"\b", facts) for w in words)

    # ---- the one entry point -----------------------------------------------------------
    def next_message(self, now: dt.datetime | None = None, plan_reviewed_today: bool = False) -> str | None:
        """At most one companion message, or None. Call it from the proactive tick."""
        now = now or dt.datetime.now().astimezone()
        if not self.c.get("enabled", True) or self._quiet(now):
            return None
        day = now.date()
        if int(self.memory.kv_get(self._k("count", day)) or 0) >= int(self.c["max_per_day"]):
            return None
        last_user = self.memory.last_user_message_time()
        if last_user is not None and last_user.tzinfo is None:
            last_user = last_user.astimezone()
        since_user = (now - last_user) if last_user else None
        if since_user is not None and since_user < dt.timedelta(minutes=10):
            return None   # you're mid-conversation: don't interrupt with a question
        last = self.memory.kv_get("companion:last")
        if last:
            try:
                if now - dt.datetime.fromisoformat(last) < dt.timedelta(hours=2):
                    return None   # space them out
            except ValueError:
                pass
        talked_today = bool(last_user and last_user.date() == day)

        # a few days of silence: say hello (once per silence)
        days = int(self.c.get("missed_you_days") or 0)
        if days and since_user and since_user >= dt.timedelta(days=days) and not self.memory.kv_get(f"companion:missed:{last_user.date()}"):
            self.memory.kv_set(f"companion:missed:{last_user.date()}", "1")
            self._mark("missed", now)
            return f"Hey, I haven't heard from you in {since_user.days} days. How have things been?"

        # evening: how was your day (unless the planning review already asked it)
        if (self.c.get("evening_checkin") and now.time() >= self.evening and not plan_reviewed_today
                and not self._done("evening", day)):
            self._mark("evening", now)
            return random.choice([
                "How was your day? Anything good happen, or anything I should know for tomorrow?",
                "How did today go? Tell me the best part, and anything that went wrong.",
                "Evening! How was your day? Anything you want me to remember or sort out for tomorrow?"])

        # midday: only if you've been around today
        if (self.c.get("midday_checkin") and talked_today and dt.time(12, 30) <= now.time() < dt.time(15, 30)
                and not self._done("midday", day)):
            self._mark("midday", now)
            return random.choice([
                "How's your day going so far? Anything I can take off your plate?",
                "Quick check-in: how's the day treating you? Need a hand with anything?",
                "How are things going today? Did you get to what you wanted to this morning?"])

        # getting to know you: one topic a day, while you're around (talked in the last 3 hours)
        if (self.c.get("getting_to_know") and since_user is not None and since_user < dt.timedelta(hours=3)
                and dt.time(10, 0) <= now.time() < self.evening and not self._done("know", day)):
            for topic, question, words in TOPICS:
                if topic == "call_me" and self.address_as:
                    continue   # already set: user.address_as
                if self.memory.kv_get(f"companion:asked:{topic}") or self._known(words):
                    continue
                self.memory.kv_set(f"companion:asked:{topic}", day.isoformat())
                self._mark("know", now)
                return question
        return None
