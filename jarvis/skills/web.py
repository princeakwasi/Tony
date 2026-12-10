from __future__ import annotations

import httpx
from bs4 import BeautifulSoup

from .base import Skill, SkillError

UA = "Mozilla/5.0 (compatible; JarvisAssistant/0.1)"


class WebSearch(Skill):
    name = "web_search"
    always_offer = True
    keywords = "google look up find online internet latest current who won reviews price"
    description = "Search the internet for current information, news, facts, prices, docs. Returns titles, URLs and snippets."
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "search query"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
        },
        "required": ["query"],
    }

    def run(self, query: str, max_results: int = 5) -> str:
        try:
            from ddgs import DDGS
        except ImportError as e:
            raise SkillError("ddgs package not installed") from e
        results = []
        last = ""
        for attempt in range(2):                       # the free backend rate-limits; one quiet retry before giving up
            try:
                results = list(DDGS().text(query, max_results=max_results))
                break
            except Exception as e:
                last = str(e)
                import time as _t
                _t.sleep(1.5)
        if not results:
            # a soft answer, NOT an ERROR: a rate-limited search isn't a crash, and ERROR makes the model loop
            return (f"I couldn't get web results for “{query}” just now (the free search service is busy or returned "
                    f"nothing{': ' + last[:120] if last else ''}). Try again in a minute, or give me a source URL to "
                    "read with fetch_page.")
        return "\n\n".join(f"[{i+1}] {r.get('title','')}\n{r.get('href','')}\n{r.get('body','')}" for i, r in enumerate(results))


class FetchPage(Skill):
    name = "fetch_page"
    keywords = "url link http https website article webpage summarise read"
    description = "Download a web page by URL and return its readable text. Use after web_search to read a result."
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "http(s) URL"},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 20000, "default": 6000},
        },
        "required": ["url"],
    }

    def run(self, url: str, max_chars: int = 6000) -> str:
        if not url.startswith(("http://", "https://")):
            raise SkillError("url must start with http:// or https://")
        try:
            r = httpx.get(url, headers={"User-Agent": UA}, timeout=20, follow_redirects=True)
            if r.status_code in (401, 403) or looks_like_login(str(r.url), r.text):
                raise SkillError(LOGIN_WALL)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise SkillError(f"fetch failed: {e}") from e
        return html_to_text(r.text)[:max_chars]


LOGIN_WALL = ("this page needs a sign-in, and fetch_page can't sign in. Don't ask the user for cookies, passwords or "
              "keys. Read it in the browser instead: browser_tabs and browser_switch_tab (if the user has it open in "
              "Tony's Edge window), or open_edge_window so they can sign in there once.")


def looks_like_login(final_url: str, html: str) -> bool:
    """A sign-in page: we were sent to a login address, or the page is a password form."""
    import re
    if re.search(r"/(login|log-in|signin|sign-in|sso|auth|oauth2?|account/login)\b", final_url, re.I):
        return True
    if not re.search(r"<input[^>]+type=[\"']?password", html or "", re.I):
        return False
    return len(html_to_text(html)) < 1500   # mostly just the form (an article with a small login box is still read)


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript", "svg", "form"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    lines = (ln.strip() for ln in root.get_text("\n").splitlines())
    return "\n".join(ln for ln in lines if ln)
