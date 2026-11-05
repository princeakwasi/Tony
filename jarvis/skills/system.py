from __future__ import annotations

import datetime as dt
import platform
import webbrowser

from .base import Skill, SkillError


class SystemStatus(Skill):
    name = "system_status"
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
    description = "Open a website or URL in the user's default web browser."
    parameters = {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}

    def run(self, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if not webbrowser.open(url):
            raise SkillError("no browser available")
        return f"Opened {url}"


def now_string() -> str:
    """Injected into the system prompt so the model always knows the date without a tool call."""
    return dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
