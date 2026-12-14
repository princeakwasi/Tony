"""Background services shared by every interface: reminders, proactive messages (planning, warnings, follow-ups)
and the daily blog job. Messages fan out to all attached outputs (terminal, Telegram)."""
from __future__ import annotations

import logging
from typing import Protocol

from jarvis.proactive import ProactiveLoop
from jarvis.scheduler import DailyJob, ReminderWatcher

log = logging.getLogger(__name__)


class Output(Protocol):
    def notify(self, text: str, alert: bool) -> None: ...
    def blog_draft(self, draft_id: int) -> None: ...


class Runtime:
    def __init__(self, app, outputs: list[Output]):
        self.app = app
        self.outputs = outputs
        self._stoppers = []
        try:
            app.runtime = self   # so a service started later (Telegram) can join the outputs
        except Exception:
            pass

    def say(self, text: str, alert: bool = False, remember: bool = True, speech: str | None = None) -> None:
        """Proactive message: recorded once in the conversation, delivered to every output. `speech` is an optional
        shorter version for outputs that read messages aloud (the dashboard)."""
        if remember:
            self.app.agent.inject_assistant(text)
        for o in self.outputs:
            try:
                if speech and getattr(o, "accepts_speech", False):
                    o.notify(text, alert, speech=speech)
                else:
                    o.notify(text, alert)
            except Exception:
                log.exception("output failed")

    def send_file(self, path: str, caption: str = "") -> str | None:
        """A file from a background job: to every output that can take one (Telegram). -> where it went, or None."""
        where = []
        for o in self.outputs:
            fn = getattr(o, "broadcast_file", None)
            if fn is None:
                continue
            try:
                got = fn(path, caption)
                if got:
                    where.append(got)
            except Exception:
                log.exception("sending a file failed")
        return " and ".join(dict.fromkeys(where)) or None

    def start(self) -> None:
        from jarvis import channels
        channels.set_fallback(self.send_file)
        try:                                       # Tony switching browsers by himself is said to the user at once
            from jarvis.integrations import browser
            browser.set_notice(lambda text: self.say(text, alert=True))
        except Exception:
            log.exception("couldn't set the browser notice")
        w = ReminderWatcher(self.app.memory, self._reminder_fired)
        w.start()
        self._stoppers.append(w.stop)
        loop = ProactiveLoop(self.app.agent.proactive, lambda m, alert: self.say(m, alert))
        loop.start()
        self._stoppers.append(loop.stop)
        b = self.app.cfg.get("briefing", {}) or {}
        if b.get("enabled", True) and b.get("time") and str(b.get("time")).lower() != "first":
            job = DailyJob(b["time"], self.brief_now, "~/.jarvis/brief_last", until=b.get("until") or None)
            job.start()
            self._stoppers.append(job.stop)
        if (self.app.cfg.get("overnight") or {}).get("enabled", True):
            from jarvis.overnight import OvernightRunner
            night = OvernightRunner(self.app, lambda t: self.say(t, alert=True, remember=True))
            night.start()
            self._stoppers.append(night.stop)
        sc = self.app.cfg.get("selfcheck") or {}
        if sc.get("enabled", True) and sc.get("time", "08:20"):
            from jarvis.selfcheck import daily
            job = DailyJob(sc.get("time", "08:20"), lambda: daily(self.app, lambda t: self.say(t, alert=True, remember=True)),
                           "~/.jarvis/selfcheck_last", until=sc.get("until") or "20:00")
            job.start()
            self._stoppers.append(job.stop)
        if self.app.cfg.get("blog", {}).get("auto_sync", True):
            self._start_blog_drip()
        self._start_view_counter()
        self._start_publish_plan()
        self._start_school_watch()
        self._start_share_retries()
        self._start_watchers()
        self._start_self_repair()
        kc = self.app.cfg.get("kali") or {}
        if kc.get("enabled", True) and kc.get("auto_sync", True):
            from jarvis import kali
            job = DailyJob(kc.get("sync_time", "07:40"),
                           lambda: kali.sync(self.app, lambda t: self.say(t, alert=False, remember=True)),
                           "~/.jarvis/kali_synced")
            job.start()
            self._stoppers.append(job.stop)
        rv = self.app.cfg.get("review") or {}
        if rv.get("enabled", True):                  # once a week: what I learned, what keeps failing, what's stale
            from jarvis import review
            job = DailyJob(rv.get("time", "18:30"),
                           lambda: review.weekly(self.app, lambda t: self.say(t, alert=False, remember=True)),
                           "~/.jarvis/review_checked")
            job.start()
            self._stoppers.append(job.stop)
        try:   # a Google sign-in link opened on this computer finishes by itself: say so in the chat
            from jarvis.integrations import google_auth
            from jarvis.skills.google_connect import connected_message
            google_auth._listeners[:] = [lambda _m: self.say(connected_message(self.app.cfg), alert=True)]
        except Exception:
            log.exception("couldn't listen for Google sign-ins")
        self._start_daily_drafts()
        self._start_blog_report()

    def _reminder_fired(self, r: dict) -> None:
        """A reminder is due: tell the user everywhere, and ring them on Telegram if it was marked 'call me'."""
        import threading

        from jarvis.integrations import phone_call
        from jarvis.skills.reminders import CALL_MARK
        text = str(r.get("text", ""))
        wants_call = text.startswith(CALL_MARK) or phone_call.settings(self.app.cfg)["reminders"] == "all"
        clean = text.removeprefix(CALL_MARK).strip()
        self.say(f"⏰ Reminder: {clean}", alert=True)
        if wants_call:
            def ring() -> None:
                done = phone_call.ring_or_alert(self.app.cfg, f"Reminder from {getattr(self.app.agent, 'name', 'Tony')}: "
                                                              f"{clean}", notify=lambda m: self.say(m, alert=True,
                                                                                                    remember=False))
                log.info("reminder call: %s", done)
            threading.Thread(target=ring, daemon=True, name="reminder-call").start()

    def brief_now(self) -> None:
        """Build and deliver the morning brief to every output (and keep today's copy for the dashboard)."""
        import datetime as dt
        import json

        from jarvis.morning_brief import build_brief
        from jarvis.skills.base import SkillContext

        b = build_brief(SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router), ask_plan=True)
        self.app.memory.kv_set("brief:today", json.dumps({"date": dt.date.today().isoformat(), "text": b["text"],
                                                         "speech": b["speech"]}))
        self.say(b["text"], alert=True, speech=b["speech"])

    def _start_blog_drip(self, interval: float = 60) -> None:
        """Drafts waiting on this computer go into Blogger by themselves, one at a time at the configured pace
        (a steady drip looks nothing like the burst that got the blog flagged)."""
        import threading

        stop = threading.Event()
        state = {"backoff_until": 0.0, "told": False}

        def tick() -> None:
            import time

            from jarvis.skills.base import SkillContext, SkillError
            from jarvis.skills.blog import blog_cfg, local_only_drafts, sync_next_draft
            ctx = SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            if not blog_cfg(ctx).get("blogger_blog_id") or time.time() < state["backoff_until"]:
                return
            try:
                r = sync_next_draft(ctx)
            except SkillError as e:
                state["backoff_until"] = time.time() + 6 * 3600   # Blogger said no: don't hammer it
                if not state["told"]:
                    state["told"] = True
                    self.say(f"📤 I couldn't send a draft into Blogger ({str(e)[:160]}). I'll try again in a few hours.",
                             alert=False, remember=False)
                return
            if r is None:
                return
            state["told"] = False
            log.info("blog drip: draft #%s sent to Blogger, %s left", r["id"], r["left"])
            if r["left"] == 0 and not local_only_drafts(ctx):
                self.say("📤 All your blog drafts are now in Blogger, ready for you to review.", alert=False, remember=False)

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    tick()
                except Exception:
                    log.exception("blog drip failed")

        self._blog_drip_tick = tick
        threading.Thread(target=loop, daemon=True, name="blog-drip").start()
        self._stoppers.append(stop.set)

    def _start_publish_plan(self, interval: float = 60) -> None:
        """The user's saved publishing plan (blog_publish_plan): at each slot, offer the next draft (or, in auto mode,
        publish and share it). Checked every minute; a slot missed while Tony was closed happens once, not as a burst."""
        import threading

        from jarvis import publish_plan

        stop = threading.Event()

        def tick() -> None:
            publish_plan.run_slot(self.app, lambda m: self.say(m, alert=True), self.outputs)

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    tick()
                except Exception:
                    log.exception("publishing plan failed")

        self._publish_plan_tick = tick
        threading.Thread(target=loop, daemon=True, name="publish-plan").start()
        self._stoppers.append(stop.set)

    def _start_school_watch(self, interval: float = 60) -> None:
        """The optional daily school-portal check (school_portal action=daily): a message only when there's news."""
        import threading

        from jarvis import school

        stop = threading.Event()

        def tick() -> None:
            if not school.due_auto_check(self.app.memory):
                return
            from jarvis.skills.base import SkillContext
            skills = getattr(getattr(self.app, "registry", None), "skills", {}) or {}
            ctx = getattr(next(iter(skills.values()), None), "ctx", None) or SkillContext(  # same browser as chats
                config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            res = school.check(ctx)
            if res["status"] == "login":
                self.say("🎓 I tried your daily school-portal check, but it wants you to sign in again: sign in once "
                         "in my Edge window and I'll read it next time.", alert=False, remember=True)
            elif res["status"] == "ok" and res["new"]:
                self.say(school.report(res, only_new=True), alert=True, remember=True)

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    tick()
                except Exception:
                    log.exception("school portal check failed")

        self._school_tick = tick
        threading.Thread(target=loop, daemon=True, name="school-watch").start()
        self._stoppers.append(stop.set)

    def _start_view_counter(self) -> None:
        """Notes the blog's all-time view total every 20 minutes and just after midnight, so 'how many views today'
        has an answer even when the Blogger stats page can't be read (Blogger's API has no 'today')."""
        from jarvis.blog_views import Counter
        from jarvis.skills.base import SkillContext

        def ctx():
            skills = getattr(getattr(self.app, "registry", None), "skills", {}) or {}
            return getattr(next(iter(skills.values()), None), "ctx", None) or SkillContext(
                config=self.app.cfg, memory=self.app.memory, router=self.app.router)
        c = Counter(ctx)
        c.start()
        self._stoppers.append(c.stop)

    def _start_share_retries(self, interval: float = 60) -> None:
        """Facebook/X shares that failed for a passing reason are tried again by themselves; the user hears the result."""
        import threading

        stop = threading.Event()

        def tick() -> None:
            from jarvis.skills.base import SkillContext
            from jarvis.skills.blog import retry_due_shares
            skills = getattr(getattr(self.app, "registry", None), "skills", {}) or {}
            ctx = getattr(next(iter(skills.values()), None), "ctx", None) or SkillContext(
                config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            for msg in retry_due_shares(ctx):
                self.say(msg, alert=True, remember=True)

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    tick()
                except Exception:
                    log.exception("share retry failed")

        threading.Thread(target=loop, daemon=True, name="share-retry").start()
        self._stoppers.append(stop.set)

    def _start_self_repair(self) -> None:
        """Every half hour (the user's setting): problems with Tony's own machinery are fixed by himself and reported
        after; problems that need the user are told once a day. Not only in the morning, and not only when asked."""
        import threading

        from jarvis import autonomy
        stop = threading.Event()

        def loop() -> None:
            if stop.wait(300):                       # let start-up finish first
                return
            while True:
                try:
                    from jarvis import repair
                    repair.background(self.app, lambda m: self.say(m, alert=True, remember=True))
                except Exception:
                    log.exception("self-repair pass failed")
                mins = autonomy.settings(self.app.cfg)["check_minutes"]
                if stop.wait(mins * 60):
                    return

        threading.Thread(target=loop, daemon=True, name="self-repair").start()
        self._stoppers.append(stop.set)

    def _start_watchers(self, interval: float = 60) -> None:
        """Pages the user asked Tony to keep an eye on ('tell me when AdSense approves it'): checked when due."""
        import threading

        stop = threading.Event()

        def tick() -> None:
            from jarvis import channels, watchers
            from jarvis.integrations import phone_call
            from jarvis.skills.base import SkillContext
            skills = getattr(getattr(self.app, "registry", None), "skills", {}) or {}
            ctx = getattr(next(iter(skills.values()), None), "ctx", None) or SkillContext(   # same browser as chats
                config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            say = lambda m: self.say(m, alert=True, remember=True)
            watchers.run_due(ctx, notify=say, send_photo=lambda p, c: channels.send_file(p, c),
                             call=lambda text: phone_call.ring_or_alert(self.app.cfg, text, notify=say))
            try:                                         # news alerts ('tell me when there's news about X')
                from jarvis import news_alerts
                news_alerts.run_due(self.app.memory, notify=say)
            except Exception:
                log.exception("news alerts failed")

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    tick()
                except Exception:
                    log.exception("page watch failed")

        self._watch_tick = tick
        threading.Thread(target=loop, daemon=True, name="page-watch").start()
        self._stoppers.append(stop.set)

    def _start_blog_report(self) -> None:
        """The daily Blogger report (jarvis.blog_report), every evening at blog.daily_report_time."""
        from jarvis import blog_report
        st = blog_report.settings(self.app.cfg)
        if not st["on"]:
            return

        def run() -> None:
            from jarvis.skills.base import SkillContext
            ctx = SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            blog_report.daily(ctx, lambda m: self.say(m, alert=False, remember=True))

        job = DailyJob(st["time"], run, "~/.jarvis/blog_report_last")
        job.start()
        self._stoppers.append(job.stop)

    def _start_daily_drafts(self, interval: float = 60) -> None:
        """The user's standing order: N trending news drafts every day, spread over the day (jarvis.daily_drafts).
        Its settings are read at every tick, so a change made in chat counts at once."""
        import threading

        stop = threading.Event()

        def tick() -> None:
            from jarvis import daily_drafts
            from jarvis.skills.base import SkillContext
            ctx = SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router)
            daily_drafts.tick(ctx, say=lambda m: self.say(m, alert=False, remember=True))

        def loop() -> None:
            while not stop.wait(interval):
                try:
                    tick()
                except Exception:
                    log.exception("daily news drafts failed")

        self._daily_drafts_tick = tick
        threading.Thread(target=loop, daemon=True, name="daily-drafts").start()
        self._stoppers.append(stop.set)

    def stop(self) -> None:
        for s in self._stoppers:
            s()
