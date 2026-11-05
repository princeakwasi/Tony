"""Best-effort desktop notifications, no extra dependencies."""
from __future__ import annotations

import platform
import shutil
import subprocess


def desktop_notify(title: str, message: str) -> bool:
    system = platform.system()
    try:
        if system == "Darwin":
            script = f'display notification {_osa(message)} with title {_osa(title)}'
            subprocess.run(["osascript", "-e", script], timeout=5, capture_output=True)
            return True
        if system == "Linux" and shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], timeout=5, capture_output=True)
            return True
        if system == "Windows":
            ps = (
                "[void][Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
                "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
                f"$n.Visible=$true;$n.ShowBalloonTip(10000,{_ps(title)},{_ps(message)},'Info');Start-Sleep 6;$n.Dispose()"
            )
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def _osa(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ps(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"
