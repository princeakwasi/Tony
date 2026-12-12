from __future__ import annotations

import re

from jarvis import spill

from .base import Skill, SkillError

_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})")


def video_id(url_or_id: str) -> str:
    s = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = _ID.search(s)
    if not m:
        raise SkillError("couldn't find a YouTube video id in that link")
    return m.group(1)


def _ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


class YouTubeTranscript(Skill):
    name = "youtube_transcript"
    description = "Get the transcript of a YouTube video from its link, to summarise it or answer questions about it."
    keywords = "youtube video summarise summarize watch transcript captions subtitles"
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "YouTube link or video id"},
            "language": {"type": "string", "default": "en"},
            "timestamps": {"type": "boolean", "default": False},
        },
        "required": ["url"],
    }

    def run(self, url: str, language: str = "en", timestamps: bool = False) -> str:
        vid = video_id(url)
        try:
            from youtube_transcript_api import YouTubeTranscriptApi

            fetched = YouTubeTranscriptApi().fetch(vid, languages=[language, "en"])
        except ImportError as e:
            raise SkillError("youtube-transcript-api not installed") from e
        except Exception as e:  # no captions, video private, IP blocked...
            raise SkillError(f"no transcript available: {type(e).__name__}: {str(e).splitlines()[0][:200]}") from e
        snippets = list(fetched)
        if timestamps:
            # group into ~30s blocks so timestamps stay useful without bloating context
            blocks, cur, t0 = [], [], None
            for s in snippets:
                t0 = s.start if t0 is None else t0
                cur.append(s.text)
                if s.start - t0 >= 30:
                    blocks.append(f"[{_ts(t0)}] {' '.join(cur)}")
                    cur, t0 = [], None
            if cur:
                blocks.append(f"[{_ts(t0)}] {' '.join(cur)}")
            text = "\n".join(blocks)
        else:
            text = " ".join(s.text for s in snippets)
        dur = _ts(snippets[-1].start) if snippets else "?"
        head = f"[video {vid}, ~{dur} long, {len(text)} chars]\n"
        return head + spill.clip(text, spill.SHOW - len(head))     # a long video: the rest is kept for read_more
