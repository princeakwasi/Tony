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
                   "Calculator, Settings, Camera, VS Code... (Start-menu apps and Store apps). To close one: close_app.")
    from jarvis.integrations.apps import APP_WORDS_RE as _APPS
    triggers = rf"\b(open|launch|start)\b(?! (a |the )?(new )?(tab|folder|file|page|plan|publishing)).{{0,20}}\b{_APPS}\b"
    parameters = {"type": "object", "properties": {"app": {"type": "string", "description": "application name"}}, "required": ["app"]}

    def run(self, app: str) -> str:
        from jarvis.integrations.apps import AppError, open_app
        try:
            found = open_app(app)
        except AppError as e:
            raise SkillError(str(e)) from e
        except OSError as e:
            raise SkillError(f"couldn't open '{app}': {e}") from e
        return f"Opened {found}." if found.lower() == app.strip().lower() else f"Opened {found} (for '{app}')."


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
