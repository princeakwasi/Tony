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
    keywords = "launch start open application program app"
    description = "Launch a desktop application on the computer, e.g. Spotify, VS Code, calculator, terminal, file manager."
    parameters = {"type": "object", "properties": {"app": {"type": "string", "description": "application name"}}, "required": ["app"]}

    def run(self, app: str) -> str:
        app = app.strip()
        if not re.fullmatch(r"[\w .+-]{1,60}", app):
            raise SkillError("invalid application name")
        system = platform.system()
        try:
            if system == "Darwin":
                r = subprocess.run(["open", "-a", app], capture_output=True, text=True, timeout=15)
                if r.returncode:
                    raise SkillError(f"couldn't open '{app}': {r.stderr.strip()}")
            elif system == "Windows":
                os.startfile(app)  # type: ignore[attr-defined]  # resolves PATH and registered App Paths
            else:
                candidates = [app, app.lower(), app.lower().replace(" ", "-"), app.lower().replace(" ", "")]
                exe = next((shutil.which(c) for c in candidates if shutil.which(c)), None)
                if exe:
                    subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                elif shutil.which("gtk-launch"):
                    r = subprocess.run(["gtk-launch", candidates[2]], capture_output=True, text=True, timeout=15)
                    if r.returncode:
                        raise SkillError(f"couldn't find an app called '{app}'")
                else:
                    raise SkillError(f"couldn't find an app called '{app}'")
        except OSError as e:
            raise SkillError(f"couldn't open '{app}': {e}") from e
        return f"Opened {app}."


def now_string() -> str:
    """Injected into the system prompt so the model always knows the date without a tool call."""
    return dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
