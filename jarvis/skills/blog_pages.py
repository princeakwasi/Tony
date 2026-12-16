"""Static pages on the user's Blogger blog (About, Contact, Privacy Policy, Disclaimer, Terms...): write, publish and
check them, through the Blogger API (the same sign-in the posts use).

A Blogger *page* is not a post: it has its own fixed address (/p/about-us.html), isn't dated or listed with the posts and
stays put. Tony writes the page, the user approves it (the approval shows the title and the start of the text), then it
is published and read back from the live address before anyone is told it's done. He never deletes a page.
"""
from __future__ import annotations

import re

import httpx

from .base import Skill, SkillError
from .blog import blog_cfg, blogger_request, markdown_to_html, sanitize_html

# an unfilled blank ("[Your email]", "[PHONE NUMBER]", "{{name}}", "INSERT ...") must not go live on a public page
PLACEHOLDER = re.compile(r"\[[^\]\n]{3,60}\]|\{\{[^}]*\}\}|\bINSERT\b|\bYOUR[ _-][A-Z]{2,}\b|(?i:lorem ipsum)")
MIN_WORDS = 60


def words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", re.sub(r"<[^>]+>", " ", text or "")))


def to_html(content: str) -> str:
    """Markdown or HTML in, clean Blogger HTML out."""
    c = (content or "").strip()
    html = c if re.search(r"<(p|h[1-6]|ul|ol|div)\b", c, re.I) else markdown_to_html(c)
    return sanitize_html(html)


def blanks(html: str) -> list[str]:
    return sorted({m.group(0) for m in PLACEHOLDER.finditer(re.sub(r"<[^>]+>", " ", html or "")) if not m.group(0).startswith("[http")})[:6]


def _same(a: str, b: str) -> bool:
    n = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return n(a) == n(b)


class BlogPages(Skill):
    name = "blog_pages"
    description = ("Publish a STATIC Blogger page on the user's blog (About Us, Contact Us, Privacy Policy, Disclaimer, "
                   "Terms and Conditions), change one, or list the blog's pages. Static pages keep a fixed address, apart "
                   "from the posts. action='create' needs a title and the full content you composed (Markdown or HTML); "
                   "publish=false makes a draft page instead. action='update' needs page_id (from action='list') and the "
                   "new title/content. Never invent details such as an email or street address: ask the user, or make a "
                   "draft page. Always asks first; checks the live page afterwards. (To just OPEN Blogger's Pages screen "
                   "in the browser use blogger_page.)")
    keywords = "blogger static pages about-us privacy-policy disclaimer terms-and-conditions adsense-required"
    triggers = (r"\b(create|make|add|write|publish|build|put up|set up)\b[^.?!\n]{0,40}\b(about( us)?|contact( us)?|privacy|disclaimer|"
                r"terms( (and|&) conditions| of (use|service))?|static|policy)\b[^.?!\n]{0,20}\bpages?\b"
                r"|\b(static|blogger) pages?\b"
                r"|\bnew page\b[^.?!\n]{0,30}\b(blog|blogger|site|website)\b"
                r"|\b(blog|blogger|site|website)\b[^.?!\n]{0,30}\bnew page\b")
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["create", "update", "list"], "default": "list"},
        "title": {"type": "string", "description": "the page's title, e.g. 'Privacy Policy'"},
        "content": {"type": "string", "description": "the whole page (Markdown or HTML), written out in full"},
        "page_id": {"type": "string", "description": "update only: the id from action='list'"},
        "publish": {"type": "boolean", "default": True, "description": "false = save as a draft page, not live"}},
        "required": ["action"]}
    risky = True

    def describe_call(self, args: dict) -> str:
        act = args.get("action") or "list"
        if act == "list":
            return "list the static pages on your Blogger blog"
        body = to_html(args.get("content") or "") if args.get("content") else ""
        start = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()[:240]
        live = "PUBLISH it live on your blog" if args.get("publish", True) else "save it as a DRAFT page"
        verb = "change the page" if act == "update" else "create the page"
        return f"{verb} “{args.get('title') or '?'}” on your Blogger blog and {live} ({words(body)} words). It starts: {start}…"

    # ---- the three actions
    def run(self, action: str = "list", title: str = "", content: str = "", page_id: str = "", publish: bool = True) -> str:
        if not blog_cfg(self.ctx).get("blogger_blog_id"):
            raise SkillError("I don't know which blog is yours yet: set the Blogger blog first (blog.blogger_blog_id)")
        if action == "list":
            return self._list()
        if action == "create":
            return self._create(title, content, publish)
        if action == "update":
            return self._update(page_id, title, content)
        raise SkillError("action must be create, update or list")

    def _pages(self) -> list[dict]:
        res = blogger_request(self.ctx, "GET", "/pages", params={"view": "ADMIN", "fetchBodies": "false",
                                                                "status": ["live", "draft"]})
        return list(res.get("items") or [])

    def _list(self) -> str:
        pages = self._pages()
        if not pages:
            return "The blog has no static pages yet."
        return "Static pages on the blog:\n" + "\n".join(
            f"- {p.get('title')} ({str(p.get('status', 'LIVE')).lower()}), id {p.get('id')}, {p.get('url') or 'no address yet'}" for p in pages)

    def _check(self, title: str, content: str, publish: bool) -> str:
        if not (title or "").strip():
            raise SkillError("give the page a title")
        html = to_html(content)
        if words(html) < MIN_WORDS:
            raise SkillError(f"the page has only {words(html)} words: write the whole page first (at least {MIN_WORDS} words, "
                             "and real information, not filler).")
        left = blanks(html)
        if left and publish:
            raise SkillError("the page still has blanks that must not go live: " + ", ".join(left) + ". Ask the user for "
                             "the real details (never invent an address, phone number or email), or save it with "
                             "publish=false as a draft page and tell them what to fill in.")
        return html

    def _create(self, title: str, content: str, publish: bool) -> str:
        html = self._check(title, content, publish)
        clash = next((p for p in self._pages() if _same(p.get("title", ""), title)), None)
        if clash:                                                  # a second copy of a page is a worse problem than none
            raise SkillError(f"there is already a page called “{clash.get('title')}” (id {clash.get('id')}, "
                             f"{clash.get('url') or 'no address yet'}). Use action='update' with that id to change it.")
        res = blogger_request(self.ctx, "POST", "/pages/", params={} if publish else {"isDraft": "true"},
                              json={"kind": "blogger#page", "title": title.strip(), "content": html})
        return self._confirm(res, title, publish, "created")

    def _update(self, page_id: str, title: str, content: str) -> str:
        if not (page_id or "").strip():
            raise SkillError("which page? Use action='list' to get its id")
        body: dict = {}
        if title.strip():
            body["title"] = title.strip()
        if content.strip():
            body["content"] = self._check(title or "page", content, True)
        if not body:
            raise SkillError("nothing to change: give a new title or new content")
        res = blogger_request(self.ctx, "PATCH", f"/pages/{page_id.strip()}", json=body)
        return self._confirm(res, title or res.get("title", ""), res.get("status", "LIVE") != "DRAFT", "updated")

    def _confirm(self, res: dict, title: str, publish: bool, did: str) -> str:
        """Read it back: from Blogger, and (for a live page) from its public address. Only then say it's done."""
        pid = res.get("id", "")
        got = blogger_request(self.ctx, "GET", f"/pages/{pid}", params={"view": "ADMIN"}) if pid else res
        status, url = str(got.get("status") or res.get("status") or "").upper(), got.get("url") or res.get("url") or ""
        if publish and status != "LIVE":
            raise SkillError(f"I {did} the page, but Blogger shows it as {status or 'not live'}, not live. Check it in the "
                             "Pages screen of Blogger before telling the user it's published.")
        if not publish:
            return (f"Saved “{title}” as a DRAFT page (id {pid}); it isn't visible to visitors. Publish it from Blogger's "
                    "Pages screen, or ask me to publish it once the blanks are filled.")
        seen = "I haven't been able to open its public address yet to double-check it"
        if url:
            try:
                r = httpx.get(url, timeout=20, follow_redirects=True)
                if r.status_code == 200 and title.strip().lower()[:20] in r.text.lower():
                    seen = "I opened its public address and it shows the page"
                else:
                    seen = f"its public address answered {r.status_code} (a new page can take a minute to appear)"
            except httpx.HTTPError:
                pass
        return (f"The page “{title}” is {did} and LIVE at {url} (id {pid}). {seen}.\n"
                "It doesn't appear in the blog's menu by itself: in Blogger, Layout, the Pages gadget (or the menu "
                "gadget) has to list it. Tell the user that, and offer to open that screen for them.")
