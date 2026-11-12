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


# ---- music files on this computer -----------------------------------------------------------------------------

AUDIO = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma")
SKIP = {"appdata", "node_modules", ".git", "$recycle.bin", "windows", "program files", "program files (x86)"}


def music_folders() -> list:
    from pathlib import Path
    home = Path.home()
    out = [home / "Music", home / "Downloads", home / "Desktop", home / "Documents", home / "OneDrive" / "Music",
           home / "OneDrive" / "Desktop", home / "Videos"]
    try:
        from .blog import desktop_dir
        out.append(desktop_dir())
    except Exception:
        pass
    seen, uniq = set(), []
    for f in out:
        try:
            r = f.resolve()
        except OSError:
            continue
        if r.is_dir() and r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def find_music(query: str = "", folders=None, limit: int = 60, max_entries: int = 40000, seconds: float = 10) -> list:
    """Audio files whose name contains every word of the query (all audio files if the query is empty)."""
    import os
    import time
    words = [w for w in re.split(r"[\W_]+", (query or "").lower()) if w]
    found, scanned, deadline = [], 0, time.monotonic() + seconds
    stack = list(folders if folders is not None else music_folders())
    while stack and len(found) < limit and scanned < max_entries and time.monotonic() < deadline:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            scanned += 1
            name = e.name.lower()
            if e.is_dir(follow_symlinks=False):
                if not name.startswith(".") and name not in SKIP:
                    stack.append(e.path)
            elif name.endswith(AUDIO):
                flat = re.sub(r"[\W_]+", " ", name)
                if all(w in flat for w in words):
                    from pathlib import Path
                    found.append(Path(e.path))
    return found


def open_with_player(path) -> None:
    """Open a file (song or playlist) in the computer's default player."""
    import os
    import platform
    import subprocess
    if platform.system() == "Windows":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def tony_music_dir():
    from pathlib import Path
    d = Path.home() / "Music" / "Tony"
    d.mkdir(parents=True, exist_ok=True)
    return d


class PlayMyMusic(Skill):
    name = "play_my_music"
    description = ("Play music files that are already ON THIS COMPUTER (Music, Downloads, Desktop, Documents folders) in "
                   "the default music player: a song or artist by name, or everything shuffled if no name is given. Use "
                   "when they say 'play my music', 'play the song I downloaded', or want music without internet.")
    keywords = "play my music songs on my computer laptop local files mp3 offline downloaded song music folder shuffle"
    parameters = {"type": "object", "properties": {
        "query": {"type": "string", "description": "words from the song/artist file name; empty = shuffle everything"}}}

    def run(self, query: str = "") -> str:
        import random
        q = "" if GENERIC.match(query or "") else (query or "").strip()
        files = find_music(q)
        if not files:
            where = ", ".join(p.name for p in music_folders()) or "your folders"
            raise SkillError(f"no music files{' matching ' + repr(q) if q else ''} on this computer (looked in {where}). "
                             "Offer to stream it with play_music instead.")
        if len(files) == 1:
            open_with_player(files[0])
            return f"Playing {files[0].stem} (from {files[0].parent}) in your music player."
        if not q:
            random.shuffle(files)
        playlist = tony_music_dir() / "tony-playlist.m3u"
        playlist.write_text("#EXTM3U\n" + "\n".join(str(f) for f in files) + "\n", encoding="utf-8")
        open_with_player(playlist)
        names = ", ".join(f.stem for f in files[:3])
        return f"Playing {len(files)} song(s) from your computer in your music player, starting with: {names}."


# ---- free, legally shareable music -------------------------------------------------------------------------------

IA = "https://archive.org"
FREE_LICENSE = re.compile(r"creativecommons\.org/(licenses|publicdomain)|publicdomain", re.I)


def license_name(url: str) -> str:
    m = re.search(r"creativecommons\.org/licenses/([a-z\-]+)/([\d.]+)", url or "", re.I)
    if m:
        return f"CC {m.group(1).upper()} {m.group(2)}"
    return "public domain" if "publicdomain" in (url or "").lower() else "a Creative Commons licence"


def free_music_search(query: str, http=None, rows: int = 20) -> list[dict]:
    """Creative Commons albums/tracks from the Internet Archive's netlabels collection (independent labels that release
    their music for free). Only items with a free licence are returned."""
    http = http or httpx
    words = " ".join(re.findall(r"[\w']+", query or ""))[:100]
    q = "collection:(netlabels) AND mediatype:(audio)" + (f" AND ({words})" if words else "")
    r = http.get(f"{IA}/advancedsearch.php", timeout=20, params={
        "q": q, "fl[]": ["identifier", "title", "creator", "licenseurl"], "rows": rows, "output": "json",
        "sort[]": "downloads desc"})
    docs = ((r.json() or {}).get("response") or {}).get("docs") or []
    return [d for d in docs if FREE_LICENSE.search(str(d.get("licenseurl") or ""))]


def first_mp3(identifier: str, http=None) -> dict | None:
    http = http or httpx
    meta = http.get(f"{IA}/metadata/{identifier}", timeout=20).json() or {}
    lic = str((meta.get("metadata") or {}).get("licenseurl") or "")
    if not FREE_LICENSE.search(lic):
        return None
    for f in meta.get("files") or []:
        name = str(f.get("name") or "")
        if name.lower().endswith(".mp3") and int(f.get("size") or 0) < 40 * 2**20:
            return {"name": name, "title": f.get("title") or name.rsplit("/", 1)[-1][:-4], "license": lic}
    return None


CCM = "https://ccmixter.org/api/query"


def ccmixter_search(query: str, http=None, limit: int = 15) -> list[dict]:
    """Creative Commons tracks from ccMixter. -> [{"url", "title", "artist", "license"}] (MP3s only)."""
    http = http or httpx
    params = {"f": "json", "limit": limit, "sort": "rank"}
    if query:
        params.update(search=" ".join(re.findall(r"[\w']+", query))[:80], search_type="any")
    data = http.get(CCM, params=params, timeout=20).json() or []
    out = []
    for t in data if isinstance(data, list) else []:
        lic = str(t.get("license_url") or "")
        if not FREE_LICENSE.search(lic):
            continue
        for f in t.get("files") or []:
            url = str(f.get("download_url") or "")
            mime = str((f.get("file_format_info") or {}).get("mime_type") or "")
            if url and (url.lower().endswith(".mp3") or mime == "audio/mpeg"):
                out.append({"url": url, "title": t.get("upload_name") or "track", "artist": t.get("user_name") or
                            "unknown artist", "license": lic, "page": t.get("file_page_url") or url})
                break
    return out


def _save_stream(url: str, dest) -> None:
    tmp = dest.with_name(dest.name + ".part")
    try:
        with httpx.stream("GET", url, timeout=60, follow_redirects=True) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        with open(tmp, "rb") as f:
            from jarvis.integrations.browser import sniff
            if sniff(f.read(32)) != "audio":
                raise ValueError("not an audio file")
        tmp.rename(dest)
    finally:
        tmp.unlink(missing_ok=True)


class DownloadFreeMusic(Skill):
    name = "download_free_music"
    description = ("Download a FREE, legally shareable song (Creative Commons, from independent labels on the Internet "
                   "Archive) to the computer's Music/Tony folder and play it. Good for 'download any song and play it'. "
                   "Commercial artists' songs (e.g. Sarkodie, Black Sherif, Drake) are NOT free to download: for those "
                   "use play_music to stream, or play_my_music for copies the user already owns.")
    keywords = "download song music mp3 free download any song save music offline creative commons legal"
    parameters = {"type": "object", "properties": {
        "query": {"type": "string", "description": "genre, mood or artist; empty = any popular free song"},
        "play": {"type": "boolean", "default": True}}}

    def run(self, query: str = "", play: bool = True) -> str:
        import random
        q = "" if GENERIC.match(query or "") else (query or "").strip()
        try:
            items = free_music_search(q)
        except Exception as e:
            raise SkillError(f"couldn't reach the free music library (archive.org): {e}") from e
        if not q:
            random.shuffle(items)
        if not items:                          # second free library
            try:
                tracks = ccmixter_search(q)
            except Exception:
                tracks = []
            if not q:
                random.shuffle(tracks)
            for t in tracks[:5]:
                from .download import safe_name, unique
                dest = unique(tony_music_dir() / safe_name(f"{t['artist']} - {t['title']}.mp3"))
                try:
                    _save_stream(t["url"], dest)
                except Exception:
                    continue
                credit = f"“{t['title']}” by {t['artist']}, {license_name(t['license'])} ({t['page']})"
                if play:
                    open_with_player(dest)
                    return f"Downloaded and playing {credit}. Saved to {dest}."
                return f"Downloaded {credit} to {dest}."
            raise SkillError(f"no free-licensed music matches '{q}' in the free libraries. Songs by commercial artists "
                             "usually aren't free there: offer to stream it now with play_music, play a copy they own "
                             "with play_my_music, or download it from a site that offers it (browse_web, then "
                             "browser_download its Download button).")
        for item in items[:6]:
            try:
                track = first_mp3(item["identifier"])
            except Exception:
                continue
            if not track:
                continue
            artist = item.get("creator") or "unknown artist"
            artist = artist[0] if isinstance(artist, list) else artist
            from .download import safe_name, unique
            dest = unique(tony_music_dir() / safe_name(f"{artist} - {track['title']}.mp3"))
            try:
                _save_stream(f"{IA}/download/{item['identifier']}/{track['name']}", dest)
            except Exception:
                continue
            credit = (f"“{track['title']}” by {artist}, {license_name(track['license'])} "
                      f"({IA}/details/{item['identifier']})")
            if play:
                open_with_player(dest)
                return f"Downloaded and playing {credit}. Saved to {dest}."
            return f"Downloaded {credit} to {dest}."
        raise SkillError("found free music but couldn't download a track from it just now; try again in a moment")
