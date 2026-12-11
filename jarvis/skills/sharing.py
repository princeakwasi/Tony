"""Give the user things where they're talking to Tony: a screenshot of their screen, or a file from the computer.
On Telegram it arrives as a photo/file in the chat; on the dashboard it appears under the reply."""
from __future__ import annotations

import datetime as dt

from jarvis import channels
from jarvis.config import expand

from .base import Skill, SkillError
from .files import _FileSkill

NO_CHANNEL = ("(I can only send it while you're chatting with me on Telegram or the dashboard; in voice mode it's "
              "just saved.)")


_sleep = __import__("time").sleep     # tests make waiting instant


def web_target(ctx, what: str) -> str | None:
    """'the Blogger dashboard', 'adsense', 'blogger.com', 'https://...' -> the address to open in Tony's Edge window;
    None when it isn't a website (a folder, the command line, an app)."""
    import re as _re
    w = (what or "").strip()
    low = _re.sub(r"\b(my|the|in edge|on edge|in the edge window|page|website|site)\b", " ", w.lower())
    low = " ".join(low.split())
    if _re.match(r"^(https?://|www\.)", w, _re.I):
        return w if w.lower().startswith("http") else "https://" + w
    if _re.fullmatch(r"[\w-]+(\.[\w-]+)*\.(com|org|net|io|gh|edu|gov|co|uk|app|ai|info)(/\S*)?", low):
        return "https://" + low
    blog_id = ((ctx.config or {}).get("blog") or {}).get("blogger_blog_id") or ""
    if _re.search(r"\b(tony|your|jarvis)('s)? (own )?dashboard\b", w, _re.I):
        return None                                  # Tony's own dashboard window: not a website to open
    stats = f"https://www.blogger.com/blog/stats/week/{blog_id}" if blog_id else "https://www.blogger.com"
    posts = f"https://www.blogger.com/blog/posts/{blog_id}" if blog_id else "https://www.blogger.com"
    sites = [(r"^(blogger |blog )?(dashboard|stats|statistics|viewers|views|traffic)( screen)?$|^blogger$|"
              r"^(blogger|blog) (stats|statistics|dashboard)$", stats),
             (r"^(blogger |blog )?(posts|drafts|post list)$", posts),
             (r"^adsense( dashboard)?$", "https://adsense.google.com"), (r"^gmail|^email$|^inbox$", "https://mail.google.com"),
             (r"^youtube studio$", "https://studio.youtube.com"), (r"^youtube$", "https://www.youtube.com"),
             (r"^facebook$", "https://www.facebook.com"), (r"^(x|twitter)$", "https://x.com"),
             (r"^google calendar$|^calendar$", "https://calendar.google.com"), (r"^google drive$|^drive$",
                                                                               "https://drive.google.com")]
    for pat, url in sites:
        if _re.search(pat, low):
            return url
    if _re.search(r"^(school |student )?portal$", low):
        try:
            from jarvis import school
            return school.portal(ctx.memory, ctx.config).get("url") or None
        except Exception:
            return None
    return None


class SendScreenshot(_FileSkill):
    name = "send_screenshot"
    description = ("Take a screenshot and SEND THE PICTURE to the user (on Telegram as a photo, on the dashboard under the "
                   "reply). To show them something that isn't open yet, pass `open`: a folder ('Downloads', "
                   "'C:\\TonyApps'), 'command line' (with `command` to run in it, e.g. 'dir' or 'ipconfig'), a file, or "
                   "an app; Tony opens it, waits for its window and captures ONLY that window. For a window that's "
                   "already open, pass `window` ('the terminal', 'Chrome', words from its title). Neither = the whole "
                   "screen. It doesn't describe it: use look_at_screen only if they also ask what's on it.")
    keywords = ("send screenshot screen shot picture of my screen capture show me my screen send it here photo of screen "
                "open folder command line cmd terminal and screenshot it")
    triggers = (r"\bscreen ?shot\b|\b(snap|capture|grab|send|show)\b.*\bscreen\b|\b(picture|photo|image) of (my|the|that"
                r"|this) (screen|folder|window|command|terminal)\b")
    parameters = {"type": "object", "properties": {
        "open": {"type": "string", "description": "open this first, then capture it: a WEBSITE ('the Blogger dashboard', "
                                                  "'adsense', 'gmail', an address: opened in Tony's Edge window), a "
                                                  "folder name or path, 'command line', a file path, or an app name"},
        "command": {"type": "string", "description": "with open='command line': a command to run in it first, e.g. "
                                                     "'dir C:\\TonyApps' or 'ipconfig'"},
        "window": {"type": "string", "description": "an already-open window: 'terminal', 'cmd', 'chrome', or words from "
                                                    "its title"},
        "wait_seconds": {"type": "number", "default": 2, "minimum": 0, "maximum": 60,
                         "description": "how long to let it load or the command run before the picture"},
        "each_screen": {"type": "boolean", "default": False,
                        "description": "send every screen as its own picture (for 'all my screens')"},
        "monitor": {"type": "integer", "minimum": 0, "description": "ONLY if they name one screen: 1 = the main (laptop) screen, 2 = the second / extended screen, 3 = a third, 0 = all in one wide picture. Leave it out otherwise: with two or more screens, every screen is sent"}}}

    def is_risky(self, args: dict) -> bool:          # running a command is an action: ask first
        return bool((args.get("command") or "").strip())

    def precheck(self, args: dict) -> str | None:   # a picture of Blogger's New post page = an empty draft made
        from jarvis import blogger_map as bm
        target = str(args.get("open") or "")
        if bm.opens_new_editor(target) and not bm.may_create(getattr(self.ctx, "user_text", "") or ""):
            return bm.NO_CREATE
        return None

    def describe_call(self, args: dict) -> str:
        if args.get("command"):
            return f"open the command line, run  {args['command']}  in it, and send you a screenshot of that window"
        if args.get("open"):
            return f"open {args['open']} and send you a screenshot of its window"
        return f"send you a screenshot of {args.get('window') or 'your screen'}"

    def run(self, window: str = "", monitor: int | None = None, open: str = "", command: str = "",
            wait_seconds: float = 2, each_screen: bool = False) -> str:
        from jarvis.integrations import screen_windows as sw

        from .vision import _SCREENS, grab, grab_screen, screen_name
        if not (open or window or command) and (each_screen or monitor is None):
            first = grab_screen(1)                       # no screen named: every screen, one picture each
            if _SCREENS["count"] <= 1:
                return self._send(first, screen_name(1))
            outs = [self._send(first, screen_name(1))]
            for n in range(2, _SCREENS["count"] + 1):
                outs.append(self._send(grab_screen(n), screen_name(n)))
            return f"{len(outs)} screen(s): " + " | ".join(outs)
        if command and not open:
            open = "command line"
        if window and not open and web_target(self.ctx, window):
            open, window = window, ""                    # 'the dashboard' named as a window: it's the website
        url = web_target(self.ctx, open) if open and not command else None
        if url and "blogger.com/blog/" in url:          # a Blogger page: the same route as blogger_page
            from .blogger_site import BloggerPage
            return BloggerPage(self.ctx).run(page=open, wait_seconds=wait_seconds)
        if url:                                          # a website: in Tony's Edge window, photographed by the browser
            from jarvis.integrations.browser import BrowserError, get_browser
            from jarvis import school
            school.use_edge(self.ctx)
            folder = expand((self.ctx.config or {}).get("python", {}).get("workdir", "~/jarvis-workspace")) / "screenshots"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"page-{dt.datetime.now():%Y%m%d-%H%M%S}.png"
            try:
                b = get_browser(self.ctx)
                r = b.goto(url)
                if r.get("left_editor"):                 # it redirected into Blogger's New post editor: undone
                    raise SkillError(f"{r['left_editor']}. Tell the user exactly this; don't open it again.")
                extra = 4.0 if "/stats/" in url else 0.0     # Blogger's stat cards and charts fill in after the page
                _sleep(max(0.0, min(float(wait_seconds or 0), 30.0)) + extra)
                b.screenshot(str(path))
            except BrowserError as e:
                raise SkillError(f"couldn't open {url} in my Edge window: {e}. Try again: it reconnects by itself") from e
            note = " (it's asking you to sign in)" if r.get("login") else ""
            return self._send(path.read_bytes(), f"{r.get('title') or url} in my Edge window{note}")
        if open:
            from jarvis.integrations.opener import OpenError, open_thing
            before = {w["hwnd"] for w in sw.list_windows()} if sw.supported() else set()
            try:
                got = open_thing(open, command, check_path=self.resolve)
            except OpenError as e:
                raise SkillError(f"couldn't open '{open}': {e}") from e
            wait = max(0.0, min(float(wait_seconds or 0), 60.0)) + (2.0 if command else 0.0)
            if sw.supported():
                win = sw.wait_for_window(window or got["find"], before)
                if win is None:
                    raise SkillError(f"I opened {got['label']}, but its window didn't appear, so I took no picture "
                                     "(I won't send the whole screen instead). Try again, or name the window.")
                sw.bring_to_front(win)
                _sleep(1.0 + wait)
                try:
                    png = sw.capture(win)
                except Exception as e:
                    raise SkillError(f"opened {got['label']} but couldn't capture its window: {e}") from e
                what = f"{got['label']}: just that window, {sw.describe(win)}"
            else:
                _sleep(1.5 + wait)
                png = grab_screen(0 if monitor is None else monitor)
                what = f"{screen_name(0 if monitor is None else monitor)}, with {got['label']} opened on it (single windows can only be captured on Windows)"
        else:
            png, what = grab(window, 1 if monitor is None else monitor)
        return self._send(png, what)

    def _send(self, png: bytes, what: str) -> str:
        folder = expand((self.ctx.config or {}).get("python", {}).get("workdir", "~/jarvis-workspace")) / "screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now()
        path = folder / f"screen-{now:%Y%m%d-%H%M%S}.png"
        path.write_bytes(png)
        try:
            caption = (f"{what[0].upper()}{what[1:]} at {now:%H:%M}")[:200]
            where = channels.send_file(str(path), caption)
        except Exception as e:
            raise SkillError(f"took the screenshot ({path}) but couldn't send it: {e}") from e
        if where:
            return (f"Sent a screenshot of {what} to the user on {where}. Tell them exactly that (whole screen or which "
                    "window); don't describe it unless they asked what's on it.")
        return f"Took a screenshot of {what} and saved it to {path}. {NO_CHANNEL}"


class OpenFolder(_FileSkill):
    name = "open_folder"
    description = ("Open a folder in File Explorer on the computer so the user can see it ('open my Downloads folder', "
                   "'open C:\\TonyApps'). To also SEND them a picture of it, use send_screenshot with open=<folder> "
                   "instead (it opens it and captures that window).")
    keywords = "open folder file explorer show folder directory downloads documents desktop pictures"
    triggers = r"\bopen\b.{0,40}\b(folder|directory|file explorer|explorer)\b"
    parameters = {"type": "object", "properties": {"folder": {"type": "string", "description": "a folder name or path"}},
                  "required": ["folder"]}

    def run(self, folder: str) -> str:
        from jarvis.integrations.opener import folder_path, open_folder
        p = folder_path(folder)
        if p is None:
            raise SkillError(f"there's no folder '{folder}' (search_files can find it by name)")
        p = self.resolve(str(p))
        open_folder(p)
        return f"Opened {p} in File Explorer."


class SendFileToMe(_FileSkill):
    name = "send_file_to_me"
    description = ("SEND a file from the computer to the user (on Telegram as a file/photo, on the dashboard as a link): "
                   "a document, PDF, photo, song, report. Give its path (find it first with search_files if needed). "
                   "Files holding keys or passwords are never sent.")
    keywords = "send me the file send it to me share file to my phone telegram document pdf photo song report attach"
    triggers = r"\bsend (it|that|this|them|the \w+|me)\b.*\b(file|pdf|document|photo|picture|song|mp3|report|here|phone|telegram)\b"
    parameters = {"type": "object", "properties": {
        "path": {"type": "string", "description": "the file's path or name"}}, "required": ["path"]}

    def run(self, path: str) -> str:
        p = self.resolve(path)
        if not p.is_file():
            raise SkillError(f"no file at {p} (search_files can find it by name)")
        if p.stat().st_size > 50 * 2**20:
            raise SkillError(f"{p.name} is over 50 MB, too big to send on Telegram")
        try:
            where = channels.send_file(str(p), p.name)
        except Exception as e:
            raise SkillError(f"couldn't send {p.name}: {e}") from e
        if where:
            return f"Sent {p.name} to you on {where}."
        return f"{p.name} is at {p}. {NO_CHANNEL}"
