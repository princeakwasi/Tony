"""Nothing goes out under the user's name with made-up claims. Before an email (a job application, a pitch) is even
offered for approval, it's checked against what's real: links must open, "attached" needs an attachment, no
[placeholders] left, and claims about the user's blog (views, number of posts, "high-traffic") must match Blogger.
"""
from __future__ import annotations

import re

URL_RE = re.compile(r"https?://[^\s)<>\]\"'|]+|\b[\w-]+\.blogspot\.com/[^\s)<>\]\"'|]+", re.I)
ATTACH_RE = re.compile(r"\b(attached|attachment|enclosed|see the file)\b", re.I)
PLACEHOLDER_RE = re.compile(r"\[(?:ADD:[^\]]*|your [^\]]*|email|phone|name|blog url|link|date|company)\]", re.I)
VIEWS_RE = re.compile(r"(\d[\d,.]*)\s*(k|thousand)?\s*\+?\s*(?:monthly |daily |weekly )?(views|page ?views|readers|visitors|"
                      r"subscribers|followers)\b", re.I)
POSTS_RE = re.compile(r"(\d[\d,]*)\s*\+?\s*(?:(?:published|original|news|blog|written|full)\s+){0,3}"
                      r"(articles|posts|stories)\b", re.I)
BIG_RE = re.compile(r"\b(high[- ]traffic|popular (blog|site|news site)|large (audience|readership)|thousands of "
                    r"(readers|visitors)|millions of|widely read|leading (blog|news site))\b", re.I)


def _num(s: str, k: str | None) -> float:
    n = float(s.replace(",", ""))
    return n * 1000 if k else n


def blog_facts(ctx) -> dict:
    """What's true about the user's blog right now: {"url", "live_posts", "views_all", "recent": [(title, url)]}.
    Values Blogger couldn't give are None."""
    facts: dict = {"url": None, "live_posts": None, "views_all": None, "recent": []}
    if not ((ctx.config or {}).get("blog") or {}).get("blogger_blog_id"):
        return facts
    from .base import SkillError
    from .blog import blogger_live_posts, blogger_request
    try:
        info = blogger_request(ctx, "GET", "") or {}
        facts["url"] = info.get("url")
        facts["live_posts"] = int((info.get("posts") or {}).get("totalItems"))
    except (SkillError, TypeError, ValueError):
        pass
    try:
        pv = blogger_request(ctx, "GET", "/pageviews", params=[("range", "all")])
        for c in pv.get("counts", []):
            if c.get("timeRange") == "ALL_TIME":
                facts["views_all"] = int(c["count"])
    except (SkillError, TypeError, ValueError, KeyError):
        pass
    try:
        facts["recent"] = [(p["title"], p["url"]) for p in blogger_live_posts(ctx, limit=5)]
    except SkillError:
        pass
    return facts


def facts_line(f: dict) -> str:
    bits = []
    if f.get("url"):
        bits.append(f"runs the blog {f['url']}")
    if f.get("live_posts") is not None:
        bits.append(f"{f['live_posts']} published posts")
    if f.get("views_all") is not None:
        bits.append(f"{f['views_all']:,} views in total so far")
    line = ("The user " + ", ".join(bits) + ".") if bits else ""
    if f.get("recent"):
        line += " Real recent posts: " + "; ".join(f"“{t}” {u}" for t, u in f["recent"][:5])
    return line


def link_problem(url: str, http=None) -> str | None:
    import httpx
    http = http or httpx
    full = url if url.startswith("http") else "https://" + url
    try:
        r = http.get(full.rstrip(".,;:"), timeout=10, follow_redirects=True)
    except Exception:
        return None                                   # can't check (offline): don't block on it
    if r.status_code >= 400:
        return f"the link {full} doesn't open ({r.status_code}): it doesn't exist. Remove it or use a real one"
    return None


def check_claims(ctx, text: str, attachments: int = 0, http=None, facts: dict | None = None) -> list[str]:
    """Problems that must be fixed before this goes out under the user's name (empty = fine)."""
    text = text or ""
    problems = []
    if ATTACH_RE.search(text) and not attachments:
        problems.append("it says something is attached, but nothing is attached")
    left = sorted(set(m.group(0) for m in PLACEHOLDER_RE.finditer(text)))
    if left:
        problems.append("it still has placeholders to fill in: " + ", ".join(left[:6])
                        + " (ask the user for these; never make them up)")
    for url in list(dict.fromkeys(m.group(0) for m in URL_RE.finditer(text)))[:8]:
        p = link_problem(url, http)
        if p:
            problems.append(p)
    claims_views = [(m.group(0), _num(m.group(1), m.group(2))) for m in VIEWS_RE.finditer(text)]
    claims_posts = [(m.group(0), _num(m.group(1), None)) for m in POSTS_RE.finditer(text)]
    if claims_views or claims_posts or BIG_RE.search(text):
        f = facts if facts is not None else blog_facts(ctx)
        views, posts = f.get("views_all"), f.get("live_posts")
        if views is not None:
            for said, n in claims_views:
                if n > views:
                    problems.append(f"it claims “{said}”, but the blog has {views:,} views in total")
            big = BIG_RE.search(text)
            if big and views < 10000:
                problems.append(f"it calls the blog “{big.group(0)}”, but it has {views:,} views in total")
        if posts is not None:
            for said, n in claims_posts:
                if n > posts:
                    problems.append(f"it claims “{said}”, but the blog has {posts} published posts")
    return problems
