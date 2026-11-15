"""Blogger pages, for real: learn every page of the user's Blogger dashboard, then open any of them, click a button
that is really there (by its exact label), read what the page actually shows, and send a screenshot of it."""
from __future__ import annotations

import datetime as dt
import time

from jarvis import blogger_map as bm
from jarvis.config import expand

from .base import Skill, SkillError

_sleep = time.sleep


def _browser(ctx):
    from jarvis import school
    from jarvis.integrations.browser import get_browser
    school.use_edge(ctx)                      # the user's Blogger sign-in lives in Tony's Edge window
    return get_browser(ctx)


class LearnBlogger(Skill):
    name = "learn_blogger"
    description = ("Learn the user's Blogger site: visit EVERY page of their Blogger dashboard in Tony's Edge window "
                   "(posts, stats, comments, earnings, pages, layout, theme, settings and anything else in the sidebar) "
                   "and remember what each page shows and which buttons and links it has. Use when asked to learn or "
                   "study Blogger, or what Tony knows about the Blogger pages (show=true just tells the saved map).")
    keywords = "learn blogger study blogger site explore every page what pages buttons blogger map know blogger"
    triggers = r"\b(learn|study|explore|go through|map)\b.{0,30}\bblogger\b|\bblogger\b.{0,30}\b(every|each|all) pages?\b"
    parameters = {"type": "object", "properties": {
        "show": {"type": "boolean", "default": False,
                 "description": "only tell what's already learned (no browsing)"}}}

    def run(self, show: bool = False) -> str:
        data = bm.load(self.ctx.memory)
        if show and data.get("pages"):
            return bm.describe(data)
        if not bm.blog_id(self.ctx):
            raise SkillError("I don't know which blog is yours yet: set the Blogger blog first (blog id), then ask again")
        try:
            data = bm.learn(self.ctx, _browser(self.ctx), sleep=_sleep)
        except PermissionError as e:
            raise SkillError(f"{e}. Sign in to Blogger once in my Edge window, then ask me again") from e
        except Exception as e:
            raise SkillError(f"couldn't go through the Blogger pages: {e}. Try again: the browser reconnects by itself") from e
        return (f"I went through {len(data['pages'])} Blogger page(s) and saved what's on each.\n" + bm.describe(data)
                + "\n(Tell the user this list as it is.)")


class BloggerPage(Skill):
    name = "blogger_page"
    description = ("Open a page of the user's Blogger (stats/dashboard, posts, comments, earnings, pages, layout, theme, "
                   "settings...) in Tony's Edge window, optionally CLICK buttons or links on it by their exact label "
                   "(e.g. 'Last 30 days', 'Drafts', 'Published'), then SEND A SCREENSHOT of it and return what the page "
                   "actually shows, word for word. Use this for anything about a Blogger page: opening it, clicking on "
                   "it, a screenshot of it, or what's on it.")
    keywords = ("blogger page open blogger click blogger screenshot blogger dashboard stats comments earnings settings "
                "theme layout posts drafts what does blogger show")
    triggers = (r"\bblogger\b|\bblog(ger)? (dashboard|stats|statistics|comments|earnings|settings|theme|layout)\b"
                r"|\bscreen ?shot of (the |my )?dashboard\b|\bearnings page\b|\badsen[cs]e\b.{0,40}\b(approv|review|status)")
    parameters = {"type": "object", "properties": {
        "page": {"type": "string", "description": "which Blogger page: 'stats', 'posts', 'comments', 'earnings', "
                                                  "'pages', 'layout', 'theme', 'settings', or a name from the learned map"},
        "click": {"type": "array", "items": {"type": "string"},
                  "description": "labels of buttons/links to click on that page, in order, exactly as the user named "
                                 "them (e.g. ['Drafts'] or ['Last 30 days'])"},
        "screenshot": {"type": "boolean", "default": True, "description": "send the user a picture of the page"},
        "wait_seconds": {"type": "number", "default": 2, "minimum": 0, "maximum": 30}},
        "required": ["page"]}

    def is_risky(self, args: dict) -> bool:          # opening and looking is safe; a click that changes things asks
        import re
        return any(re.search(r"\b(delete|remove|trash|publish|revert|reset|update|save|apply|disable|turn off|"
                             r"unpublish|spam|approve|send|pay)\b", str(c), re.I) for c in (args.get("click") or []))

    def describe_call(self, args: dict) -> str:
        clicks = " then click " + " > ".join(args.get("click") or []) if args.get("click") else ""
        return f"open Blogger {args.get('page', '')}{clicks}" + (" and send you a screenshot" if args.get("screenshot", True) else "")

    def run(self, page: str = "stats", click: list | None = None, screenshot: bool = True, wait_seconds: float = 2) -> str:
        bid = bm.blog_id(self.ctx)
        if not bid:
            raise SkillError("I don't know which blog is yours yet: set the Blogger blog first (blog id)")
        data = bm.load(self.ctx.memory)
        found = bm.find_page(data, bid, page)
        if found is None:
            raise SkillError(f"there's no Blogger page called '{page}'. " + bm.describe(data))
        name, url = found
        b = _browser(self.ctx)
        try:
            r = bm.open_page(b, url, front=True)              # Tony's own Blogger tab, reused
            extra = 3.0 if "/stats/" in url else 0.0          # stat cards and charts fill in after the page loads
            if extra or wait_seconds:
                _sleep(min(float(wait_seconds or 0), 30.0) + extra)
                r = b.read()
        except Exception as e:
            raise SkillError(f"couldn't open the Blogger {name} page in my Edge window: {e}. Try again: it reconnects "
                             "by itself") from e
        if r.get("login"):
            raise SkillError("Blogger is asking to sign in in my Edge window, so I can't see the page. Sign in once there")
        landed = r.get("url") or url
        if not bm.landed_ok(url, landed):
            alt = bm.via_menu(b, bid, name)                   # the usual address is wrong: use Blogger's own menu
            if alt is not None:
                r, url = alt
                landed = r.get("url") or url
                self._remember(name, r, url=url)              # and remember the real address for next time
        if not bm.landed_ok(url, landed):
            raise SkillError(f"I asked Blogger for the {name} page ({url}), but it showed “{r.get('title') or landed}” "
                             f"({landed}) instead, so I'm NOT on the {name} page. Tell the user exactly that; don't "
                             "describe this page as the one they asked for.")
        done = []
        if isinstance(click, str):
            click = [click]
        for target in click or []:
            if bm._words(target) - {"the", "page", "tab", "section", "blogger"} <= bm._words(name):
                continue                                    # 'click Earnings' while already on the Earnings page
            hit = bm.match_control(r.get("elements") or [], target)
            opened = ""
            if hit is None:                                 # maybe it's inside a drop-down: open each and look
                for mn, mlabel in bm.menus(r.get("elements") or []):
                    try:
                        b.click(mn)
                        _sleep(0.8)
                        inside = b.read()
                    except Exception:
                        continue
                    hit = bm.match_control(inside.get("elements") or [], target)
                    if hit is not None:
                        r, opened = inside, mlabel
                        break
                    press = getattr(b, "press", None)       # not in this one: close it again
                    try:
                        r = press("Escape") if press else b.read()
                        r = b.read()
                    except Exception:
                        pass
            if hit is None:
                labels = ", ".join(bm._controls(r, 40)) or "(none)"
                raise SkillError(f"there's no button or link called '{target}' on the Blogger {name} page"
                                 + (f" (I clicked {', '.join(done)} first)" if done else "")
                                 + f". What the page really has: {labels}. Tell the user exactly this; don't click "
                                 "something else instead.")
            n, label = hit
            try:
                r = b.click(n)
                _sleep(1.5 + (2.0 if "/stats/" in (r.get("url") or url) else 0.0))
                r = b.read()
            except Exception as e:
                raise SkillError(f"couldn't click '{label}' on the Blogger {name} page: {e}") from e
            done.append(f"'{label}'" + (f" (in the “{opened[:40]}” menu)" if opened else ""))
        if not done:
            self._remember(name, r)
        shows = bm._summary(r, 2500)
        sent = ""
        if screenshot:
            folder = expand((self.ctx.config or {}).get("python", {}).get("workdir", "~/jarvis-workspace")) / "screenshots"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"blogger-{dt.datetime.now():%Y%m%d-%H%M%S}.png"
            try:
                b.screenshot(str(path))
            except Exception as e:
                raise SkillError(f"opened the page but couldn't take the picture: {e}") from e
            from .sharing import SendScreenshot
            what = f"Blogger {name}" + (f" after clicking {' > '.join(done)}" if done else "") + " in my Edge window"
            sent = SendScreenshot(self.ctx)._send(path.read_bytes(), what)
        return (f"Opened the Blogger {name} page ({r.get('title') or ''} — {r.get('url') or url})"
                + (f", clicked {' then '.join(done)}" if done else "") + ".\n" + (sent + "\n" if sent else "")
                + "WHAT THE PAGE SHOWS (word for word; answer ONLY from this, never from memory or a guess):\n"
                + (shows or "(the page showed no text)"))

    def _remember(self, name: str, r: dict, url: str = "") -> None:
        """Keep the map current with what was just seen."""
        try:
            data = bm.load(self.ctx.memory)
            pages = data.setdefault("pages", {})
            p = pages.setdefault(name, {"url": r.get("url", ""), "aka": ""})
            p.update(title=r.get("title") or p.get("title", ""), shows=bm._summary(r), controls=bm._controls(r))
            if url:
                p["url"] = url
            data.setdefault("blog_id", bm.blog_id(self.ctx))
            bm.save(self.ctx.memory, data)
        except Exception:
            pass
