"""Tony's map of the user's Blogger site: every page of blogger.com for their blog, what is on it, and which buttons
and links each page has, learned by visiting them in Tony's Edge window (where the user is signed in).

The map is what lets Tony open the right Blogger page, click a button that is really there (by its exact label), and
send a screenshot of it, instead of guessing. It is saved, so it is learned once and refreshed when asked (or when a
page isn't found any more).
"""
from __future__ import annotations

import datetime as dt
import json
import re

KEY = "blogger:map"
BASE = "https://www.blogger.com/blog"

# The standard sections of Blogger's dashboard for one blog (the sidebar). Learning also adds every other page the
# sidebar links to, so a section Google adds or renames is found without changing this list.
SECTIONS: list[tuple[str, str, str]] = [
    # name, address, other words the user may use for it
    ("posts", "{base}/posts/{id}", "post list drafts published scheduled all posts"),
    ("stats", "{base}/stats/week/{id}", "statistics dashboard viewers views visitors traffic overview analytics"),
    ("comments", "{base}/comments/published/{id}", "comment replies spam awaiting moderation"),
    ("earnings", "{base}/earnings/{id}", "adsense money income revenue monetise monetize"),
    ("pages", "{base}/pages/{id}", "static pages about contact page"),
    ("layout", "{base}/layout/{id}", "gadgets widgets sidebar header footer"),
    ("theme", "{base}/themes/{id}", "themes design look template customise customize"),
    ("settings", "{base}/settings/{id}", "setting options title description domain https privacy"),
]


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (s or "").lower().replace("’", "'")))


def blog_id(ctx) -> str:
    return str(((ctx.config or {}).get("blog") or {}).get("blogger_blog_id") or "")


def load(memory) -> dict:
    try:
        return json.loads(memory.kv_get(KEY, "") or "{}") if memory is not None else {}
    except (ValueError, AttributeError):
        return {}


def save(memory, data: dict) -> None:
    if memory is not None:
        memory.kv_set(KEY, json.dumps(data, ensure_ascii=False))


def standard_pages(bid: str) -> list[dict]:
    return [{"name": n, "url": u.format(base=BASE, id=bid), "aka": aka} for n, u, aka in SECTIONS]


def _label_name(label: str) -> str:
    return " ".join(re.sub(r"[^\w\s&-]", " ", label or "").lower().split())[:40]


def sidebar_pages(elements: list, bid: str) -> list[dict]:
    """Other pages of THIS blog that the page links to (the dashboard's sidebar), from the numbered element list."""
    out = []
    for el in elements or []:
        try:
            _n, kind, label, href = el[0], el[1], el[2], el[3]
        except (IndexError, TypeError):
            continue
        if kind != "link" or not href or bid not in href or "/blog/" not in href or not label.strip():
            continue
        url = href if href.startswith("http") else "https://www.blogger.com" + (href if href.startswith("/") else "/" + href)
        out.append({"name": _label_name(label), "url": url, "aka": ""})
    return out


def _summary(r: dict, chars: int = 900) -> str:
    text = ((r.get("structured") or "") + "\n" + (r.get("text") or "")).strip()
    return " ".join(text.split())[:chars]


def _controls(r: dict, limit: int = 45) -> list[str]:
    seen, out = set(), []
    for el in r.get("elements") or []:
        try:
            kind, label = el[1], (el[2] or "").strip()
        except (IndexError, TypeError):
            continue
        if not label or len(label) < 2 or label.lower() in seen:
            continue
        seen.add(label.lower())
        out.append(f"{label} ({kind})")
        if len(out) >= limit:
            break
    return out


def learn(ctx, browser, sleep=None) -> dict:
    """Visit every Blogger page for the blog and record what's on it. -> the map."""
    import time
    sleep = sleep or time.sleep
    bid = blog_id(ctx)
    if not bid:
        raise RuntimeError("no blog chosen yet (Tony needs the Blogger blog id first)")
    todo = standard_pages(bid)
    pages: dict[str, dict] = {}
    visited: set[str] = set()
    failed: list[str] = []
    i = 0
    while i < len(todo) and len(visited) < 25:
        p = todo[i]
        i += 1
        url = p["url"].split("#")[0]
        if url in visited:
            continue
        visited.add(url)
        try:
            r = browser.goto(url)
            if "/stats/" in url:
                sleep(3)
                r = browser.read()
        except Exception as e:
            failed.append(f"{p['name']} ({type(e).__name__})")
            continue
        if r.get("login"):
            raise PermissionError("Blogger is asking to sign in in my Edge window")
        name = p["name"] or _label_name(r.get("title") or "")
        if name in pages:
            name = f"{name} ({len(pages)})"
        pages[name] = {"url": r.get("url") or url, "aka": p.get("aka", ""), "title": r.get("title") or "",
                       "shows": _summary(r), "controls": _controls(r)}
        for extra in sidebar_pages(r.get("elements") or [], bid):
            if extra["url"].split("#")[0] not in visited and all(extra["url"] != t["url"] for t in todo):
                todo.append(extra)
    data = {"blog_id": bid, "learned_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "pages": pages,
            "failed": failed}
    save(ctx.memory, data)
    return data


def find_page(data: dict, bid: str, what: str) -> tuple[str, str] | None:
    """'the comments', 'blogger earnings page', 'stats' -> (name, address). Learned pages first, then the standard
    sections. None when nothing matches."""
    want = _words(what) - {"the", "my", "blogger", "blog", "page", "section", "tab", "of", "on", "in", "open", "screen",
                           "screenshot", "dashboard"} | ({"stats"} if re.search(r"\bdashboard\b", what or "", re.I) else set())
    if not want:
        want = {"stats"}                                  # 'the Blogger dashboard' / 'blogger': the stats overview
    cands = [(n, p.get("url", ""), p.get("aka", "") + " " + p.get("title", "")) for n, p in (data.get("pages") or {}).items()]
    cands += [(p["name"], p["url"], p["aka"]) for p in standard_pages(bid)]
    best, score = None, 0.0
    for name, url, aka in cands:
        nw, aw = _words(name), _words(aka)
        s = 3.0 * len(want & nw) + 1.0 * len(want & aw) + (0.5 if name in want else 0)
        if s > score:
            best, score = (name, url), s
    return best


def match_control(elements: list, target: str) -> tuple[str, str] | None:
    """The numbered element whose label is `target` (exact, then starts with, then contains, then all its words).
    -> (number, label) or None. Never picks something merely similar."""
    t = " ".join((target or "").lower().split())
    if not t:
        return None
    rows = []
    for el in elements or []:
        try:
            rows.append((str(el[0]), (el[2] or "").strip()))
        except (IndexError, TypeError):
            continue
    tw = _words(t)
    for test in (lambda l: l == t, lambda l: l.startswith(t), lambda l: t in l,
                 lambda l: bool(tw) and tw <= _words(l)):
        for n, label in rows:
            if label and test(" ".join(label.lower().split())):
                return n, label
    return None


def describe(data: dict, limit_controls: int = 12) -> str:
    """The map in words, for the model and the user."""
    pages = data.get("pages") or {}
    if not pages:
        return "I haven't learned your Blogger pages yet."
    lines = [f"Your Blogger pages (learned {data.get('learned_at', '?')}):"]
    for name, p in pages.items():
        ctl = ", ".join(c.rsplit(" (", 1)[0] for c in p.get("controls", [])[:limit_controls])
        lines.append(f"- {name}: {p.get('title') or p.get('url')}" + (f"; buttons/links: {ctl}" if ctl else ""))
    if data.get("failed"):
        lines.append("Couldn't open: " + ", ".join(data["failed"]))
    return "\n".join(lines)
