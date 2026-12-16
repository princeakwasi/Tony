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
    ("pages", "{base}/pages/{id}", "static pages about contact page"),
    ("layout", "{base}/layout/{id}", "gadgets widgets sidebar header footer"),
    ("theme", "{base}/themes/{id}", "themes design look template customise customize"),
    ("settings", "{base}/settings/{id}", "setting options title description domain https privacy"),
]


SECTION_URL = re.compile(r"^https://www\.blogger\.com/(?:u/\d+/)?blog/(?!post/|page/)((?:[a-z-]+/)+)(\d+)/?(?:[?#].*)?$", re.I)
EDITOR = re.compile(r"/(post|page)/(edit|create|new)\b|/(edit|create)\b", re.I)
REDIRECTS = re.compile(r"/earnings\b", re.I)   # Blogger's earnings link redirects to the editor — never browse it
# a control that STARTS a new post/page (clicking it opens an empty editor and does nothing useful)
CREATE_CTRL = re.compile(r"^\W*(\+\s*)?(new|create|compose|start|add)\b|\bnew (post|page|entry|story|article|item)\b", re.I)
# Blogger's New post / Create button may only be clicked when the user's OWN message says to click it. Writing a post
# never needs it (blog_draft_post saves drafts straight into Blogger), so nothing else counts: not 'open my new post',
# not 'what's new', not 'write a post about X' — and never the model's own idea of a label to click. (It used to decide
# from the label the model asked for, so click=['New post'] for 'open my new post' opened an empty editor, and Blogger
# saved an empty draft every time.)
EXPLICIT_CREATE = re.compile(r"\b(click|press|tap|hit)\b[^.?!\n]{0,15}\b(\+ ?)?(new (post|page)|create)\b"
                             r"|\bnew (post|page) button\b"
                             r"|\b(open|start)\b[^.?!\n]{0,10}\b(an? )?(empty|blank) (post|page|editor)\b", re.I)
NOT_CREATE = re.compile(r"\b(don'?t|do not|never|stop|no|without)\b[^.?!\n]{0,20}\b(click|press|tap|hit|open|start)", re.I)
# addresses that START a new post/page (an existing post's editor has its post number at the end)
NEW_EDITOR = re.compile(r"blogger\.com/(?:u/\d+/)?blog/(?:post|page)/(?:create|new)\b"
                        r"|blogger\.com/(?:u/\d+/)?blog/(?:post|page)/edit/\d+/?(?:[?#].*)?$"
                        r"|blogger\.com/post-create\.g|blogger\.com/blogger\.g\?[^#]*#(?:editor|newpost)", re.I)
EDITOR_ITEM = re.compile(r"blogger\.com/(?:u/\d+/)?blog/(?:post|page)/edit/\d+/(\d+)", re.I)
# Blogger's editor for a static PAGE (About, Contact, Privacy...). Pages are not posts: /posts/<a page's number> is
# always 'not found', which used to read as 'a brand-new empty post', so Tony took the tab off ANY page editor his
# browser touched (a click on Publish, a tab Edge restored, the user's own new page) and nobody could make a page there.
PAGE_EDITOR = re.compile(r"blogger\.com/(?:u/\d+/)?blog/page/", re.I)
NO_CREATE = ("that is Blogger's New post/Create button: it opens an empty editor, and Blogger saves an EMPTY DRAFT the "
             "moment it opens. The user didn't ask you to click it, so don't. To open or read a post: blogger_page "
             "page='posts' and click the post's TITLE. To write a post: blog_draft_post (it saves the draft straight "
             "into Blogger). To make or change a STATIC page (About, Contact, Privacy Policy...): blog_pages. Click "
             "New post / New page only if the user's own message says to click it")


def is_create_control(label: str) -> bool:
    return bool(CREATE_CTRL.search(label or ""))


def may_create(text: str) -> bool:
    """The user's current message explicitly asks to click Blogger's New post / Create button (or open an empty editor)."""
    t = text or ""
    return bool(EXPLICIT_CREATE.search(t)) and not NOT_CREATE.search(t)


def opens_new_editor(url: str) -> bool:
    return bool(NEW_EDITOR.search(url or ""))


def _get_post(ctx, pid: str, kind: str = "posts") -> tuple[dict, bool]:
    """-> (the post, or with kind='pages' the page; missing): ({}, True) when Blogger says there's no such one, ({}, False)
    when it can't be asked."""
    if not pid:
        return {}, False
    try:
        from jarvis.skills.blog import blogger_request
        return blogger_request(ctx, "GET", f"/{kind}/{pid}", params={"view": "ADMIN"}) or {}, False
    except Exception as e:
        return {}, "404" in str(e) or "not found" in str(e).lower()


def same_editor(before: str, after: str) -> bool:
    """The tab was already in this Blogger editor before Tony's click (the user's own New post or New page, say), so
    the click didn't open it and Tony mustn't take the tab off it. The address may have gained its number meanwhile."""
    b = (before or "").split("#")[0].split("?")[0].rstrip("/")
    a = (after or "").split("#")[0].split("?")[0].rstrip("/")
    if not b or not (opens_new_editor(b) or EDITOR_ITEM.search(b)):
        return False
    return a == b or (not EDITOR_ITEM.search(b) and a.startswith(b + "/") and bool(EDITOR_ITEM.search(a)))


def back_out_of_new_post(ctx, browser, landed: str, clicked: str = "", back=None, click: bool = True) -> str:
    """After a click (or any page Tony's browser landed on): if it's Blogger's editor on a brand-new, empty post, go
    back and delete the empty draft Blogger made. An existing post's editor (its title was clicked) is left alone.
    `back` takes the tab off the editor (default browser.back) and may return the editor address it last saw, which by
    then can carry the new post's number. A static PAGE's editor is judged by the page itself (never looked up as a
    post), left alone unless it's a brand-new empty one, and no page is ever deleted. -> what was done, or ''."""
    m = EDITOR_ITEM.search(landed or "")
    if not m and not opens_new_editor(landed):
        return ""
    is_page = bool(PAGE_EDITOR.search(landed or ""))
    kind = "pages" if is_page else "posts"
    pid = m.group(1) if m else ""
    post, missing = _get_post(ctx, pid, kind)
    if is_page and pid and not post:
        return ""                                  # a page Blogger couldn't show us: never take anyone off it
    if post and not _brand_new_and_empty(ctx, post, any_age=True):
        return ""                                             # it has a title or text: a real post, not a mis-click
    fresh = is_create_control(clicked) or not pid or missing or bool(post and _brand_new_and_empty(ctx, post))
    if not fresh:
        return ""
    try:
        seen = (back or browser.back)()
    except Exception:
        seen = None
    if not pid and isinstance(seen, str) and EDITOR_ITEM.search(seen):   # the address got its post number meanwhile
        pid = EDITOR_ITEM.search(seen).group(1)
        post, _ = _get_post(ctx, pid, kind)
        if post and not _brand_new_and_empty(ctx, post):   # not empty, or not made just now: not this landing's
            post = {}
    deleted = ""
    if post and is_page:
        deleted = " (Blogger may have kept it as an empty page draft under Pages; I didn't delete anything)"
    elif post:
        try:
            from jarvis.skills.blog import blogger_request
            blogger_request(ctx, "DELETE", f"/posts/{pid}")
            deleted = " and deleted the empty draft Blogger had made"
        except Exception:
            deleted = " (Blogger may have left an empty draft; the repair check deletes those)"
    how = "that click" if click or clicked else "that address"
    return (f"{how} opened Blogger's New {'page' if is_page else 'post'} editor, which nobody asked for: "
            f"I went straight back{deleted}")


def leave_new_editor(ctx, browser, landed: str, clicked: str = "", back=None, click: bool = False) -> str:
    """Tony's browser calls this for EVERY page it lands on (an address opened, a look in the background, a click),
    whoever asked: chat, a page watch, a scheduled job or a redirect. Landing on Blogger's New post editor when the
    user's own message didn't say to open one -> leave it and delete the empty draft Blogger made. -> what was done."""
    if "blogger.com" not in (landed or "") or may_create(getattr(ctx, "user_text", "") or ""):
        return ""
    return back_out_of_new_post(ctx, browser, landed, clicked, back=back, click=click)


def _brand_new_and_empty(ctx, post: dict, any_age: bool = False) -> bool:
    title = re.sub(r"\s+", " ", post.get("title") or "").strip().lower()
    body = re.sub(r"<[^>]+>|&nbsp;|\s+", "", post.get("content") or "")
    if title not in ("", "(untitled)", "untitled") or body or post.get("status", "DRAFT").upper() != "DRAFT":
        return False
    try:
        from jarvis.memory.personal import personal
        if str(post.get("id")) in {str(p.get("remote_id")) for p in personal(ctx.memory).blog_posts("", limit=2000)}:
            return False                                      # one of Tony's own drafts
    except Exception:
        pass
    if any_age:
        return True
    ts = (post.get("updated") or post.get("published") or "").strip()
    try:
        when = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - when).total_seconds() < 300   # made by this very click


def is_section_url(url: str, bid: str) -> bool:
    """A page of the blog's dashboard (posts list, stats, comments, earnings, settings...), never a post or page
    EDITOR, which learning must not open (and must never be mistaken for a dashboard page)."""
    m = SECTION_URL.match(url or "")
    return bool(m) and m.group(2) == bid and not EDITOR.search(url)


def section_of(url: str) -> str:
    """'https://www.blogger.com/blog/stats/week/123' -> 'stats' ('' if it isn't a dashboard address)."""
    m = re.search(r"blogger\.com/(?:u/\d+/)?blog/([a-z-]+)/", url or "", re.I)
    return m.group(1).lower() if m else ""


def landed_ok(asked: str, landed: str) -> bool:
    """Did Blogger really show the page asked for (and not, say, a post editor or the posts list instead)?"""
    want = section_of(asked)
    return not want or (section_of(landed) == want and not EDITOR.search(landed or ""))


def open_page(browser, url: str, front: bool = True, wait_ms: int = 0) -> dict:
    """Open a Blogger page in Tony's own Blogger tab (reused), else a new tab."""
    fn = getattr(browser, "open_in_tab", None)
    if fn is None:                                    # older/simpler browsers (and test fakes)
        r = browser.goto(url)
        return browser.read() if wait_ms and hasattr(browser, "read") else r
    return fn(url, reuse=BASE + "/", front=front, wait_ms=wait_ms)


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (s or "").lower().replace("’", "'")))


def blog_id(ctx) -> str:
    return str(((ctx.config or {}).get("blog") or {}).get("blogger_blog_id") or "")


def load(memory) -> dict:
    try:
        data = json.loads(memory.kv_get(KEY, "") or "{}") if memory is not None else {}
    except (ValueError, AttributeError):
        return {}
    bid = str(data.get("blog_id") or "")
    if bid and data.get("pages"):                      # an older map may hold post editors / the earnings
        data["pages"] = {n: p for n, p in data["pages"].items()   # redirect: neither is a page to browse
                         if is_section_url(p.get("url", ""), bid) and not REDIRECTS.search(p.get("url", ""))
                         and n != "earnings"}
    return data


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
        if not is_section_url(url, bid):              # a post's editor, 'new post', another blog...: not a section
            continue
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
    while i < len(todo) and len(visited) < 20:
        p = todo[i]
        i += 1
        url = p["url"].split("#")[0]
        if url in visited or REDIRECTS.search(url):
            continue
        visited.add(url)
        try:                                           # ONE tab, reused for every page (no pile of new tabs)
            r = open_page(browser, url, front=True)
            if "/stats/" in url:
                sleep(3)
                r = browser.read()
        except Exception as e:
            failed.append(f"{p['name']} ({type(e).__name__})")
            continue
        if r.get("login"):
            raise PermissionError("Blogger is asking to sign in in my Edge window")
        landed = r.get("url") or url
        if not landed_ok(url, landed):                 # Blogger showed something else: don't learn it under this name
            failed.append(f"{p['name']} (Blogger showed “{(r.get('title') or landed)[:60]}” instead)")
            continue
        name = p["name"] or _label_name(r.get("title") or "")
        if name in pages:
            if section_of(pages[name]["url"]) == section_of(landed):
                continue                               # the same section again (e.g. the sidebar's own link)
            name = f"{name} ({len(pages)})"
        pages[name] = {"url": landed, "aka": p.get("aka", ""), "title": r.get("title") or "",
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


def match_control(elements: list, target: str, allow_create: bool = False) -> tuple[str, str] | None:
    """The numbered element whose label is `target` (exact, then starts with, then contains, then all its words).
    -> (number, label) or None. Never picks something merely similar, and never a New post/Create button unless
    allow_create (the user's own message said to click it: may_create)."""
    t = " ".join((target or "").lower().split())
    if not t:
        return None
    rows = []
    for el in elements or []:
        try:
            rows.append((str(el[0]), (el[2] or "").strip(), str(el[1])))
        except (IndexError, TypeError):
            continue
    tw = _words(t)
    for i, test in enumerate((lambda l: l == t, lambda l: l.startswith(t), lambda l: t in l,
                              lambda l: bool(tw) and tw <= _words(l))):
        for n, label, kind in rows:
            if kind == "menu" and i:      # a closed list of choices only 'contains' the words: it must be opened first
                continue
            norm = " ".join(label.lower().split())
            if not allow_create and is_create_control(label):   # opens an empty editor = an empty draft
                continue
            if label and test(norm):
                return n, label
    return None


def menus(elements: list, limit: int = 4) -> list[tuple[str, str]]:
    """Things on the page that open a list of choices (a drop-down, a date-range picker). -> [(number, label)]
    Never the New post/Create button, even when it says it has a menu: 'looking inside' it opens an empty editor."""
    out = []
    for el in elements or []:
        try:
            if str(el[1]) in ("menu", "dropdown") and not is_create_control(el[2] or ""):
                out.append((str(el[0]), (el[2] or "").strip() or "a menu"))
        except (IndexError, TypeError):
            continue
    return out[:limit]


def menu_link(elements: list, bid: str, name: str) -> str | None:
    """The dashboard's OWN link to the section called `name` (its left menu). -> that page's address."""
    want = _words(name) - {"page", "the"}
    best, score = None, 0
    for el in elements or []:
        try:
            kind, label, href = el[1], el[2] or "", el[3] or ""
        except (IndexError, TypeError):
            continue
        if kind != "link" or not href or not want:
            continue
        url = href if href.startswith("http") else "https://www.blogger.com" + (href if href.startswith("/") else "/" + href)
        lw = _words(label)
        s_ = 2 if lw == want else 1 if want <= lw else 0
        if s_ > score and is_section_url(url, bid) and not REDIRECTS.search(url):
            best, score = url, s_
    return best


def via_menu(browser, bid: str, name: str) -> tuple[dict, str] | None:
    """When a page's usual address doesn't lead to it: find it through Blogger's own menu and open that.
    -> (the page as read, its real address), or None."""
    for start in (f"{BASE}/stats/week/{bid}", f"{BASE}/posts/{bid}"):
        try:
            r = open_page(browser, start, front=True)
        except Exception:
            continue
        if r.get("login"):
            return None
        url = menu_link(r.get("elements") or [], bid, name)
        if not url or section_of(url) == section_of(r.get("url") or start):
            continue
        try:
            r2 = open_page(browser, url, front=True)
        except Exception:
            continue
        landed = r2.get("url") or url
        if is_section_url(landed.split("?")[0], bid) and section_of(landed) == section_of(url):
            return r2, landed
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
