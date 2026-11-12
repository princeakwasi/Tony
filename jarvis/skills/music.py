"""Play music: find a song, artist, genre or mix on YouTube and start it in Tony's visible Edge window, then check it's
really playing (the video's time is moving) before saying so. Pausing/skipping stays with media_control."""
from __future__ import annotations

import datetime as dt
import json
import re
import webbrowser
from urllib.parse import urlencode

import httpx

from .base import Skill, SkillError

YT = "https://www.youtube.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36 "
      "Edg/130.0")
GENERIC = re.compile(r"^\W*((any|some|a|me|good|nice|random|the)\s+)*(music|songs?|tunes?|something|anything|track)?"
                     r"(\s+(you see|please|for me|on youtube|now))*\W*$", re.I)
MUSIC_TASTE = re.compile(r"\b(music|songs?|artist|singer|gospel|afrobeats?|highlife|hiplife|worship|praise|rap|hip ?hop|"
                         r"jazz|reggae|r&b|rnb|choir|amapiano|dancehall|band|playlist)\b", re.I)
PLAY_TRIGGER = r"\b(play|put on|listen to|stream)\b|\bmusic\b|\bsongs?\b|\bplaylist\b"


def youtube_search(query: str, http=None, limit: int = 5) -> list[dict]:
    """Search YouTube's own results page (no key). -> [{"id", "title"}]. Empty if YouTube shows a cookie screen."""
    http = http or httpx
    r = http.get(f"{YT}/results", params={"search_query": query}, timeout=15, follow_redirects=True,
                 headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    out, seen = [], set()
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})"(.{0,8000}?)"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"',
                         r.text or "", re.S):
        vid = m.group(1)
        if vid in seen:
            continue
        seen.add(vid)
        try:
            title = json.loads('"' + m.group(3) + '"')
        except ValueError:
            title = m.group(3)
        out.append({"id": vid, "title": title})
        if len(out) >= limit:
            break
    return out


def _search_via_web(ctx, query: str) -> list[dict]:
    from .web import WebSearch
    try:
        text = WebSearch(ctx).run(f"{query} youtube", max_results=8)
    except Exception:
        return []
    out = []
    for vid in dict.fromkeys(re.findall(r"youtube\.com/watch\?v=([\w-]{11})|youtu\.be/([\w-]{11})", text)):
        v = vid[0] or vid[1]
        out.append({"id": v, "title": ""})
    return out


class PlayMusic(Skill):
    name = "play_music"
    description = ("PLAY music for the user: a song, artist, genre, mood or playlist ('play some music', 'play Sarkodie', "
                   "'put on gospel', 'open YouTube and play music'). Finds it on YouTube, starts it in Tony's Edge window "
                   "and checks it's really playing. Leave query empty for any music. For pause/next/volume use "
                   "media_control.")
    keywords = ("play music song songs artist album playlist mix youtube listen put on gospel worship afrobeats highlife "
                "hiplife hip hop amapiano jazz reggae rnb something to listen to")
    triggers = PLAY_TRIGGER
    parameters = {"type": "object", "properties": {
        "query": {"type": "string", "description": "what to play: song, artist, genre or mood; empty = any music"}}}

    def _default_query(self) -> str:
        mem = getattr(self.ctx, "memory", None)
        try:   # the newest thing the user said about their music taste
            facts = list(reversed(mem.list_facts())) if mem else []
        except Exception:
            facts = []
        for f in facts:
            text = f.get("text", "") if isinstance(f, dict) else str(f)
            if MUSIC_TASTE.search(text):
                return re.sub(r"^(the )?user\s+(likes|loves|enjoys|listens to|prefers)\s+", "", text, flags=re.I).rstrip(".") + " mix"
        return f"top hits mix {dt.date.today().year}"

    def run(self, query: str = "") -> str:
        q = (query or "").strip()
        if not q or GENERIC.match(q):
            q = self._default_query()
        try:
            found = youtube_search(q)
        except Exception:
            found = []
        found = found or _search_via_web(self.ctx, q)
        # a found video plays directly; otherwise YouTube's own search page in the window, then its first video
        url_q = f"{YT}/watch?v={found[0]['id']}" if found else f"{YT}/results?" + urlencode({"search_query": q})
        title = found[0]["title"] if found else q
        try:
            from .browser_skills import OpenEdgeWindow
            from jarvis.integrations.browser import get_browser
            OpenEdgeWindow(self.ctx).run()          # a visible window with sound (his private browser is silent)
            r = get_browser(self.ctx).play(url_q)
        except Exception as e:                       # no Edge/Playwright: the user's own browser, honestly reported
            try:
                webbrowser.open(url_q + ("&autoplay=1" if found else ""))
            except Exception:
                raise SkillError(f"couldn't open YouTube to play '{q}': {e}") from e
            return (f"I opened '{title}' on YouTube in your browser (my Edge window isn't available: {str(e)[:120]}). It "
                    "usually starts by itself; if it doesn't, press play.")
        shown = r.get("title") or title
        if r.get("playing"):
            return f"Playing now: {shown} (on YouTube, in my Edge window). Say 'pause', 'next' or 'louder' any time."
        return (f"I opened {shown} in my Edge window, but it isn't playing yet ({r.get('why') or 'paused'}). Press play on "
                "it there, or ask me to try something else. (Not playing: don't say it is.)")
