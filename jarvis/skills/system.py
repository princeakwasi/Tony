from __future__ import annotations

import datetime as dt
import os
import platform
import re
import shutil
import subprocess
import webbrowser

from .base import Skill, SkillError


class SystemStatus(Skill):
    name = "system_status"
    keywords = "ram memory cpu battery disk storage full laptop computer performance"
    description = "Get computer status: battery level and charging, CPU and memory usage, disk space, OS."
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        import psutil

        lines = [f"OS: {platform.system()} {platform.release()}"]
        b = psutil.sensors_battery()
        if b:
            lines.append(f"Battery: {b.percent:.0f}% ({'charging' if b.power_plugged else 'on battery'})")
        vm = psutil.virtual_memory()
        lines.append(f"CPU: {psutil.cpu_percent(interval=0.3):.0f}%")
        lines.append(f"RAM: {vm.used/2**30:.1f}/{vm.total/2**30:.1f} GB ({vm.percent:.0f}%)")
        du = psutil.disk_usage("/")
        lines.append(f"Disk: {du.free/2**30:.0f} GB free of {du.total/2**30:.0f} GB")
        return "\n".join(lines)


class OpenUrl(Skill):
    name = "open_url"
    keywords = "open url link website in my default browser launch visit site webpage go to"
    triggers = r"\b[\w-]+\.(com|org|net|io|co|gh|uk|de|edu|gov|info|app|ai)\b(/\S*)?"
    description = ("Open a website or URL in the user's own default web browser (just opens it for them to use; it doesn't "
                   "click or play anything: to play music use play_music).")
    parameters = {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}

    def run(self, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if not webbrowser.open(url):
            raise SkillError("no browser available")
        return f"Opened {url}"


class OpenApp(Skill):
    name = "open_app"
    keywords = "launch start open application program app whatsapp spotify word excel calculator settings camera"
    description = ("Open (launch) any app installed on the computer by its name: WhatsApp, Spotify, Word, Excel, "
                   "Calculator, Settings, Camera, VS Code... (Windows: Start-menu and Store apps; Mac: everything in "
                   "Applications). Checks the app really came up. If it isn't installed, it says so and offers "
                   "install_app. To close one: close_app.")
    from jarvis.integrations.apps import APP_WORDS_RE as _APPS
    triggers = rf"\b(open|launch|start)\b(?! (a |the )?(new )?(tab|folder|file|page|plan|publishing)).{{0,20}}\b{_APPS}\b"
    parameters = {"type": "object", "properties": {"app": {"type": "string", "description": "application name"}}, "required": ["app"]}
    check_seconds = 10.0

    def run(self, app: str) -> str:
        from jarvis.integrations import apps
        before = apps.windows_before()
        try:
            found = apps.open_app(app)
        except apps.NotInstalled as e:
            raise SkillError(self._offer_install(app, e)) from e
        except apps.AppError as e:
            raise SkillError(str(e)) from e
        except OSError as e:
            raise SkillError(f"couldn't open '{app}': {e}") from e
        opened = f"Opened {found}." if found.lower() == app.strip().lower() else f"Opened {found} (for '{app}')."
        state, note = apps.started(found, app, before, timeout=self.check_seconds)
        if state == "missing":
            raise SkillError(note + ". Tell the user exactly that; don't say it opened")
        return opened + (f" {note}" if note else "")

    @staticmethod
    def _offer_install(app: str, err) -> str:
        """Not installed: look it up in the app catalogue so the user can be offered it (never installed unasked)."""
        msg = str(err)
        try:
            from .computer import _winget
            pm = _winget()
            rows = pm.search(app)
        except Exception:                                  # no installer / offline: just say it isn't there
            return msg + ". Ask the user if they'd like it installed (install_app) or meant one of the closest"
        pkg = pm.pick(app, rows) if rows else None
        if pkg is None:
            return (msg + f", and the app catalogue has nothing called '{app}' either. Ask the user for the exact "
                    "name or the website it comes from")
        others = [r["name"] for r in rows if r is not pkg and r["name"] != pkg["name"]][:2]
        return (msg + f". It can be installed: {pkg['name']} ({pkg['id']}"
                + (f", version {pkg['version']}" if pkg.get("version") else "") + ")"
                + (f"; other matches: {', '.join(others)}" if others else "")
                + f". Don't install it yet: ASK the user 'Shall I install {pkg['name']}?'; if they say yes, call "
                f"install_app with app='{pkg['id']}', then open_app")


class SelfTest(Skill):
    name = "self_test"
    description = ("Tony TESTS HIMSELF: runs a few fixed instructions through his real AI models (a standing rule, a "
                   "two-step task, 'try again', a correction, a single action) and checks he did exactly what was "
                   "asked, in order, nothing extra. Nothing is really opened or sent: the tools only record. Sends the "
                   "result and a detail file. Use for 'test yourself', 'check that you follow instructions'.")
    keywords = "test yourself self test check you follow instructions obey do you obey verify yourself"
    direct = (r"\btest yourself\b|\bself[- ]?test\b|\b(test|check) (that |if |whether )?you (obey|follow|listen)"
              r"|\brun (the |your )?(obedience|instruction) test\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        import threading

        from jarvis import channels, selftest
        cfg, router = self.ctx.config or {}, self.ctx.router
        if router is None or not (getattr(router, "chains", {}) or {}).get("chat"):
            raise SkillError("I have no AI model to test with right now")
        app = getattr(self.ctx, "app", None)
        rt = getattr(app, "runtime", None)
        embedder = getattr(getattr(app, "registry", None), "embedder", None)
        if embedder is None:
            from jarvis.llm.embed import Embedder
            embedder = Embedder(None)

        def job() -> str:
            res = selftest.run(cfg, router, embedder)
            path = selftest.save(cfg, res)
            text = selftest.summary(res)
            try:
                where = channels.send_file(str(path), "Tony self-test: every request, the tools used and the reply")
            except Exception:
                where = None
            return text + (f"\nThe full detail is in the file I sent on {where}: forward it to whoever is fixing me."
                           if where else f"\nThe full detail is saved at {path}.")

        if rt is None:                                    # no background channel: do it now
            return job()

        here = channels.current()                         # the conversation that asked: its file goes back there

        def background() -> None:
            channels.use(here)
            try:
                rt.say(job(), alert=True, remember=True)
            except Exception as e:
                rt.say(f"🧪 The self-test couldn't finish: {type(e).__name__}: {e}", alert=True, remember=True)
        threading.Thread(target=background, daemon=True, name="self-test").start()
        return ("🧪 Testing myself now with my real AI models (8 checks, about 1-3 minutes). Nothing will really be "
                "opened or sent. I'll message you the result and a detail file when it's done.")


class ProblemReport(Skill):
    name = "problem_report"
    description = ("Make a PROBLEM REPORT file (recent tool errors word for word, recent questions and answers, version, "
                   "AI models and their errors, shares waiting, calls, settings, computer, end of the log; secrets "
                   "removed) and send it to the user to forward to whoever fixes Tony.")
    keywords = "problem report diagnostics debug report errors what went wrong logs send report fix"
    direct = (r"\b(problem|diagnostics?|debug|error|bug) report\b|\bsend (me )?(the |a |your )?(logs?|diagnostics)\b"
              r"|\breport (the |your )?problems?\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis import channels
        from jarvis.diagnostics import save_report
        path = save_report(self.ctx.config or {}, self.ctx.memory, self.ctx.router)
        where = None
        try:
            where = channels.send_file(str(path), "Tony problem report (keys and passwords removed)")
        except Exception:
            where = None
        text = path.read_text(encoding="utf-8")
        summary = text.split("=== Summary ===", 1)[-1].split("===", 1)[0].strip()
        sent = f"I've sent it to you on {where}" if where else f"It's saved at {path}"
        return (f"📋 Problem report ready: {summary}. {sent}. Forward that file to whoever is fixing me (keys, tokens "
                "and passwords are removed from it).")


class SpeedReport(Skill):
    name = "speed_report"
    description = ("Why Tony is slow, from his own measurements of his recent replies: how long they took, where the time "
                   "went (AI, waiting for busy free models, tools), which models answered, and what would help.")
    keywords = "why slow speed fast taking long delay performance lag response time"
    direct = (r"\bwhy (are|is) (you|tony|he|it) (so |very |that )?(slow|taking (so )?long)|\b(so|very|too) slow\b"
              r"|\bspeed (report|check|test)\b|\bhow fast are you\b|\bwhy (do|does) (you|tony|he) take so long\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis.speed import recent, report
        return report(recent(self.ctx.memory)) if self.ctx.memory is not None else "I can't read my timings right now."


def now_string() -> str:
    """Injected into the system prompt so the model always knows the date without a tool call."""
    return dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
