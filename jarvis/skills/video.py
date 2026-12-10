"""Make YouTube videos (cartoon, anime, 3D, realistic, documentary; normal or Shorts) and upload them for review."""
from __future__ import annotations

import json
from pathlib import Path

from jarvis.config import expand

from .base import Skill, SkillError


def _folder(ctx) -> Path:
    return expand(((ctx.config or {}).get("video") or {}).get("folder", "~/Videos/Tony"))


def _find(ctx, which: str) -> dict:
    vids = sorted(_folder(ctx).glob("*/info.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not vids:
        raise SkillError("there are no videos yet: ask me to make one first")
    w = (which or "latest").strip().lower()
    if w in ("", "latest", "last", "newest", "it", "that", "this"):
        return json.loads(vids[0].read_text(encoding="utf-8"))
    if w.isdigit() and 1 <= int(w) <= len(vids):
        return json.loads(vids[int(w) - 1].read_text(encoding="utf-8"))
    for p in vids:
        d = json.loads(p.read_text(encoding="utf-8"))
        if w in d.get("title", "").lower() or w in p.parent.name.lower():
            return d
    raise SkillError(f"no video matches '{which}'")


class MakeVideo(Skill):
    name = "make_video"
    description = ("Make a complete narrated video for YouTube about a topic: script, pictures for every scene in a chosen "
                   "style (cartoon, anime, 3d, realistic, documentary), voice-over, captions and music, saved as an MP4 "
                   "with a thumbnail, title, description and tags. format 'landscape' (normal video) or 'short' (vertical "
                   "YouTube Short, under 60s). Takes a few minutes. Works offline too (video_tools). Does NOT upload: use "
                   "youtube_upload after the user has watched it.")
    keywords = "video youtube cartoon animation animated make create film clip short shorts reel story kids explainer channel"
    triggers = r"\b(video|cartoon|animation|youtube|shorts?)\b"
    parameters = {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "description": "what the video is about, as detailed as the user gave it"},
            "style": {"type": "string", "default": "cartoon", "description": "cartoon | anime | 3d | realistic | documentary, or a free description"},
            "format": {"type": "string", "enum": ["landscape", "short"], "default": "landscape"},
            "seconds": {"type": "integer", "default": 60, "description": "target length (20-300)"},
            "instructions": {"type": "string", "description": "anything else: audience, tone, characters, language level"},
        },
        "required": ["topic"],
    }

    def run(self, topic: str, style: str = "cartoon", format: str = "landscape", seconds: int = 60,
            instructions: str = "") -> str:
        from jarvis.video_maker import VideoError, make_video
        seconds = max(20, min(300, int(seconds or 60)))
        try:
            info = make_video(topic, self.ctx.router, self.ctx.config or {}, style=style, fmt=format, seconds=seconds,
                              extra=instructions)
        except VideoError as e:
            raise SkillError(str(e)) from e
        except (ImportError, OSError) as e:
            msg = str(e)
            if "_imagingft" in msg or "DLL load failed" in msg or "Application Control" in msg:
                raise SkillError("I can't make the video: Windows is blocking one of my imaging libraries (Pillow's "
                                 "font module, _imagingft), usually an Application Control / SmartScreen policy. "
                                 "Allow Python/Pillow in Windows Security, or reinstall Pillow (pip install --force-"
                                 "reinstall pillow), then try again.") from e
            raise SkillError(f"I couldn't make the video: a required library failed to load ({type(e).__name__}: "
                             f"{msg[:160]}).") from e
        notes = []
        if "card" in info["pictures"]:
            notes.append("some scenes are plain title cards because picture generation failed (check the internet, "
                         "or the GEMINI_API_KEY)")
        if info.get("animated_scenes"):
            notes.append(f"{info['animated_scenes']} scene(s) are animated (moving), the rest use camera movement")
        elif info.get("animation_note"):
            notes.append("no scenes are animated: " + info["animation_note"]
                         + ("" if "HF_TOKEN" in __import__("os").environ else
                            " (save a free Hugging Face token with  jarvis secret HF_TOKEN  for your own daily allowance)"))
        if "system" in info["voice"]:
            notes.append("the voice is the computer's built-in one because the Microsoft online voice was unreachable")
        return (f"Video ready: \"{info['title']}\" ({info['seconds']}s, {info['scenes']} scenes, {info['format']}), made in "
                f"{info['minutes_taken']} min.\nFile: {info['video']}\nThumbnail: {info['thumbnail']}\n"
                f"Title/description/tags: {Path(info['folder']) / 'youtube.txt'}\n"
                + ("Note: " + "; ".join(notes) + "\n" if notes else "")
                + "Ask the user to watch it; when they're happy, youtube_upload uploads it as private for a final check.")


class YouTubeUpload(Skill):
    name = "youtube_upload"
    description = ("Upload one of Tony's finished videos to the user's YouTube channel (default: the latest), as PRIVATE "
                   "unless they explicitly say public or unlisted, with its title, description, tags and thumbnail.")
    keywords = "upload youtube post publish video channel private unlisted public"
    parameters = {
        "type": "object",
        "properties": {
            "video": {"type": "string", "default": "latest", "description": "'latest', a number from list_videos, or words from the title"},
            "privacy": {"type": "string", "enum": ["private", "unlisted", "public"], "default": "private"},
            "made_for_kids": {"type": "boolean", "default": False, "description": "true if the video is made for children (YouTube's rule)"},
        },
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        return f"upload video '{args.get('video', 'latest')}' to YouTube as {args.get('privacy', 'private')}"

    def run(self, video: str = "latest", privacy: str = "private", made_for_kids: bool = False) -> str:
        from jarvis.integrations.google_auth import GoogleAuthError, from_config
        from jarvis.video_maker import VideoError, youtube_upload
        info = _find(self.ctx, video)
        if info.get("youtube"):
            return f"Already uploaded: {info['youtube']}"
        try:
            headers = from_config(self.ctx.config or {}).headers()
            link = youtube_upload(info, headers, privacy, made_for_kids)
        except (GoogleAuthError, VideoError) as e:
            raise SkillError(str(e)) from e
        info["youtube"] = link
        Path(info["folder"], "info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
        extra = " Open YouTube Studio to check it and make it public." if privacy == "private" else ""
        return f"Uploaded \"{info['title']}\" to YouTube ({privacy}): {link}.{extra}"


class ListVideos(Skill):
    name = "list_videos"
    description = "List the videos Tony has made (newest first) with their length and whether they're on YouTube."
    keywords = "videos made list my videos youtube uploaded"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        vids = sorted(_folder(self.ctx).glob("*/info.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]
        if not vids:
            return "No videos yet."
        rows = []
        for i, p in enumerate(vids, 1):
            d = json.loads(p.read_text(encoding="utf-8"))
            rows.append(f"{i}. {d['title']} ({d.get('seconds', '?')}s, {d.get('format')}) "
                        + (f"on YouTube: {d['youtube']}" if d.get("youtube") else "not uploaded") + f" — {d['video']}")
        return "\n".join(rows)


class VideoSettings(Skill):
    name = "video_tools"
    description = ("Tony's OWN video tools (use this, never give generic install advice: ffmpeg is already built in). "
                   "action 'status': what's installed (offline picture model, offline voice) and the current mode. "
                   "action 'install_offline': install the offline picture model and voice on this computer (~5 GB, "
                   "runs in its own window, 15-60 min). action 'mode' with mode auto|offline|online: auto = online "
                   "services first, this computer when they fail; offline = only this computer; online = never offline.")
    keywords = "offline video setup install tools mode switch video creation local pictures voice piper stable diffusion"
    triggers = r"\b(offline|install|set ?up|setup|mode)\b.*\bvideos?\b|\bvideos?\b.*\b(offline|install|set ?up|setup|mode)\b"
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["status", "install_offline", "mode"]},
            "mode": {"type": "string", "enum": ["auto", "offline", "online"]},
        },
        "required": ["action"],
    }

    def is_risky(self, args: dict) -> bool:
        return args.get("action") == "install_offline"   # downloads ~5 GB and installs software: ask first

    def describe_call(self, args: dict) -> str:
        return "install Tony's offline video tools (about 5 GB download) in a new window"

    def run(self, action: str, mode: str = "") -> str:
        from jarvis.video_maker import local_ready
        vcfg = (self.ctx.config or {}).get("video") or {}
        if action == "mode":
            if mode not in ("auto", "offline", "online"):
                raise SkillError("say which mode: auto, offline or online")
            from jarvis.config import set_user_setting
            set_user_setting("video.mode", mode)
            vcfg["mode"] = mode
            (self.ctx.config or {}).setdefault("video", vcfg)
            warn = "" if mode != "offline" or local_ready() else (
                " The offline tools aren't installed yet, so install them first (I can do that: say 'install the "
                "offline video tools').")
            return f"Video mode is now '{mode}'.{warn}"
        if action == "install_offline":
            import subprocess
            import sys
            kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE} if sys.platform == "win32" else {}
            subprocess.Popen([sys.executable, "-m", "jarvis", "video-offline-setup"], **kw)
            return ("Started installing the offline video tools in a new window (about 1 GB of software and a 4 GB picture "
                    "model; 15-60 minutes on Wi-Fi). Keep that window open until it says Done; Tony can keep working.")
        from pathlib import Path
        voice = vcfg.get("offline_voice", "en_US-ryan-high")
        has_voice = (Path.home() / ".jarvis" / "piper" / f"{voice}.onnx").is_file()
        return (f"Video mode: {vcfg.get('mode', 'auto')}. Offline pictures: {'installed' if local_ready() else 'not installed'}. "
                f"Offline voice ({voice}): {'installed' if has_voice else 'not installed'}. ffmpeg: built in. "
                + ("" if local_ready() and has_voice else "To install the offline tools, use action install_offline."))
