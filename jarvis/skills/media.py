"""Media playback and volume, dependency-free per OS:
Linux: playerctl + pactl (PulseAudio/PipeWire) | macOS: osascript | Windows: virtual media keys."""
from __future__ import annotations

import platform
import shutil
import subprocess

from .base import Skill, SkillError

ACTIONS = ["play_pause", "next", "previous", "volume_up", "volume_down", "mute", "set_volume", "get_volume"]
WIN_VK = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF}


def linux_commands(action: str, level: int | None) -> list[list[str]]:
    sink = "@DEFAULT_SINK@"
    if action in {"play_pause", "next", "previous"}:
        if not shutil.which("playerctl"):
            raise SkillError("install playerctl for media control (e.g. sudo apt install playerctl)")
        return [["playerctl", {"play_pause": "play-pause", "next": "next", "previous": "previous"}[action]]]
    if not shutil.which("pactl"):
        raise SkillError("pactl not found (PulseAudio/PipeWire needed for volume control)")
    return {
        "volume_up": [["pactl", "set-sink-volume", sink, "+10%"]],
        "volume_down": [["pactl", "set-sink-volume", sink, "-10%"]],
        "mute": [["pactl", "set-sink-mute", sink, "toggle"]],
        "set_volume": [["pactl", "set-sink-mute", sink, "0"], ["pactl", "set-sink-volume", sink, f"{level}%"]],
        "get_volume": [["pactl", "get-sink-volume", sink]],
    }[action]


def mac_script(action: str, level: int | None) -> str:
    player = ('if application "Spotify" is running then\n tell application "Spotify" to {cmd}\n'
              'else\n tell application "Music" to {cmd}\nend if')
    return {
        "play_pause": player.format(cmd="playpause"),
        "next": player.format(cmd="next track"),
        "previous": player.format(cmd="previous track"),
        "volume_up": "set volume output volume ((output volume of (get volume settings)) + 10)",
        "volume_down": "set volume output volume ((output volume of (get volume settings)) - 10)",
        "mute": "set volume output muted (not (output muted of (get volume settings)))",
        "set_volume": f"set volume without output muted\nset volume output volume {level}",
        "get_volume": "output volume of (get volume settings)",
    }[action]


def _win_key(vk: int, times: int = 1) -> None:
    import ctypes

    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)        # type: ignore[attr-defined]
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)        # KEYEVENTF_KEYUP


class MediaControl(Skill):
    name = "media_control"
    description = ("Control media that is ALREADY playing (pause, resume, next, previous) and the system volume (up, down, "
                   "mute, set a level). It can't start music by itself: to play a song, artist or any music use play_music.")
    keywords = "music song spotify pause play skip next track volume louder quieter mute sound"
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ACTIONS},
            "level": {"type": "integer", "minimum": 0, "maximum": 100, "description": "volume % for set_volume"},
        },
        "required": ["action"],
    }

    def run(self, action: str, level: int | None = None) -> str:
        if action == "set_volume" and level is None:
            raise SkillError("set_volume needs level (0-100)")
        system = platform.system()
        try:
            if system == "Linux":
                out = ""
                for cmd in linux_commands(action, level):
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                    if r.returncode:
                        raise SkillError((r.stderr or r.stdout).strip() or f"{cmd[0]} failed (is anything playing?)")
                    out = r.stdout.strip()
                return out if action == "get_volume" else f"Done: {action.replace('_', ' ')}."
            if system == "Darwin":
                r = subprocess.run(["osascript", "-e", mac_script(action, level)], capture_output=True, text=True, timeout=10)
                if r.returncode:
                    raise SkillError(r.stderr.strip())
                return f"Volume is {r.stdout.strip()}%." if action == "get_volume" else f"Done: {action.replace('_', ' ')}."
            if system == "Windows":
                if action == "get_volume":
                    raise SkillError("reading the volume isn't supported on Windows yet")
                if action == "set_volume":
                    _win_key(WIN_VK["volume_down"], 50)          # each key press is 2%
                    _win_key(WIN_VK["volume_up"], round(level / 2))
                else:
                    _win_key(WIN_VK[action], 5 if action.startswith("volume_") else 1)
                if action in ("play_pause", "next", "previous"):
                    return (f"Pressed the {action.replace('_', '/')} media key. It only affects something already loaded "
                            "in a player; it can't tell whether anything is playing.")
                return f"Done: {action.replace('_', ' ')}."
        except (OSError, subprocess.SubprocessError) as e:
            raise SkillError(str(e)) from e
        raise SkillError(f"media control not supported on {system}")
