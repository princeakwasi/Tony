from __future__ import annotations

import re

import httpx
from bs4 import BeautifulSoup

from jarvis import spill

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
        notes = []
        for name, fn in keyed_backends():       # a search with your own key first (doesn't get rate-limited away)
            try:
                results = fn(query, max_results)
            except Exception as e:              # noqa: BLE001 - the next search still gets its turn
                notes.append(f"{name}: {str(e)[:100]}")
                continue
            if results:
                return format_results(results)
            notes.append(f"{name}: no results")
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
        if not results and (self.ctx.config or {}).get("web_search", {}).get("browser_fallback", True):
            try:                                       # the free service is busy: Google (then Bing) in Tony's Edge
                got = browser_search(self.ctx, query, max_results)
                if got:
                    return format_results(got)
                notes.append("Edge: no results")
            except Exception as e:                     # noqa: BLE001 - said below, never a crash
                notes.append(f"Edge: {str(e)[:100]}")
        if not results:
            last = "; ".join(notes + ([last] if last else []))
            # a soft answer, NOT an ERROR: a rate-limited search isn't a crash, and ERROR makes the model loop
            return (f"I couldn't get web results for “{query}” just now (the free search service is busy or returned "
                    f"nothing{': ' + last[:160] if last else ''}). Try again in a minute, or give me a source URL to "
                    "read with fetch_page." + ("" if keyed_backends() else " (A Brave Search key would make searching "
                    "reliable: jarvis secret BRAVE_API_KEY)"))
        return format_results([{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")}
                               for r in results])


# ---- searches with the user's own key (as the Jarvis assistant does): Brave, then Firecrawl ----------------------
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
FIRECRAWL_URL = "https://api.firecrawl.dev/v2/search"
KEY_NAMES = ("BRAVE_API_KEY", "FIRECRAWL_API_KEY")
# The user's Jarvis assistant may already hold these keys in its .env: only these two names are ever read from it.
JARVIS_ENVS = ("~/jarvis/.env", "~/Jarvis/.env", "~/Desktop/jarvis/.env", "~/Desktop/Jarvis/.env",
               "~/Documents/jarvis/.env", "~/Documents/Jarvis/.env", "~/Documents/GitHub/jarvis/.env",
               "~/Documents/GitHub/Jarvis/.env")


def search_key(name: str) -> str:
    """NAME from Tony's own secrets (jarvis secret NAME), else from the Jarvis assistant's .env."""
    import os
    from pathlib import Path
    val = (os.environ.get(name) or "").strip()
    if val or name not in KEY_NAMES:
        return val
    for place in JARVIS_ENVS:
        try:
            path = Path(place).expanduser()
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                k, sep, v = line.strip().removeprefix("export ").partition("=")
                if sep and k.strip() == name:
                    v = v.strip().strip('"').strip("'")
                    if v:
                        return v
        except OSError:
            continue
    return ""


def _brave(query: str, n: int) -> list[dict]:
    r = httpx.get(BRAVE_URL, params={"q": query, "count": n}, timeout=15,
                  headers={"X-Subscription-Token": search_key("BRAVE_API_KEY"), "Accept": "application/json"})
    if r.status_code != 200:
        raise SkillError(f"Brave Search answered HTTP {r.status_code}")
    return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": BeautifulSoup(i.get("description", ""),
             "html.parser").get_text()} for i in ((r.json().get("web") or {}).get("results") or [])[:n]]


def _firecrawl(query: str, n: int) -> list[dict]:
    r = httpx.post(FIRECRAWL_URL, json={"query": query, "limit": n}, timeout=20,
                   headers={"Authorization": f"Bearer {search_key('FIRECRAWL_API_KEY')}"})
    if r.status_code != 200:
        raise SkillError(f"Firecrawl answered HTTP {r.status_code}")
    items = r.json().get("data") or []
    if isinstance(items, dict):
        items = items.get("web") or []
    return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("description", "")}
            for i in items[:n]]


# ---- the backup: search Google (then Bing) in Tony's own Edge window ------------------------------------------------
# His Edge window is a real browser the user is signed in to, so Google treats it like them searching (far fewer
# "are you a robot" checks than a program asking Google directly). Each search opens its own background tab and
# closes it again; the user's tabs are never touched.
GOOGLE_JS = r"""() => {
  const out = [];
  for (const h of document.querySelectorAll('a h3')) {
    const a = h.closest('a');
    if (!a || !/^https?:/.test(a.href) || /^https?:\/\/(www\.)?google\./.test(a.href)) continue;
    const box = a.closest('div.g, div.MjjYud, div[data-hveid]') || a.parentElement;
    const lines = (box ? box.innerText : '').split('\n').map(s => s.trim()).filter(s => s && s !== h.innerText.trim());
    out.push({title: h.innerText.trim(), url: a.href, snippet: lines.filter(l => l.length > 40).slice(0, 2).join(' ').slice(0, 300)});
    if (out.length >= 10) break;
  }
  return {results: out, url: location.href, text: (document.body ? document.body.innerText : '').slice(0, 800)};
}"""
BING_JS = r"""() => {
  const out = [];
  for (const li of document.querySelectorAll('li.b_algo')) {
    const a = li.querySelector('h2 a');
    if (!a || !/^https?:/.test(a.href)) continue;
    const p = li.querySelector('.b_caption p, p');
    out.push({title: a.innerText.trim(), url: a.href, snippet: (p ? p.innerText : '').trim().slice(0, 300)});
    if (out.length >= 10) break;
  }
  return {results: out, url: location.href, text: (document.body ? document.body.innerText : '').slice(0, 800)};
}"""
ROBOT = re.compile(r"unusual traffic|not a robot|i'?m not a robot|captcha|/sorry/|verify you are human|"
                   r"one last step", re.I)


def browser_search(ctx, query: str, n: int = 5) -> list[dict]:
    """Search in Tony's Edge window: Google, else Bing (a robot check or no results moves on). -> [] if neither."""
    from urllib.parse import quote_plus

    from jarvis import school
    from jarvis.integrations.browser import get_browser
    school.use_edge(ctx)                               # his real Edge window, where the user's sign-ins are
    b = get_browser(ctx)
    back = getattr(b, "back_to_edge", None)            # on Chrome only because Edge failed: Edge first
    if back is not None:
        back("searching works best in Edge, where you're signed in")
    for url, js in ((f"https://www.google.com/search?q={quote_plus(query)}&num={max(n, 5)}&hl=en", GOOGLE_JS),
                    (f"https://www.bing.com/search?q={quote_plus(query)}", BING_JS)):
        got = b.look_and_close(url, js) or {}
        if ROBOT.search(str(got.get("url") or "")) or (not got.get("results") and ROBOT.search(str(got.get("text") or ""))):
            continue                                   # a robot check: the other engine
        results = [r for r in (got.get("results") or []) if r.get("title") and r.get("url")][:n]
        if results:
            return results
    return []


def keyed_backends() -> list[tuple]:
    return [(name, fn) for name, key, fn in (("Brave", "BRAVE_API_KEY", _brave), ("Firecrawl", "FIRECRAWL_API_KEY",
                                                                                    _firecrawl)) if search_key(key)]


def format_results(results: list[dict]) -> str:
    return "\n\n".join(f"[{i+1}] {r.get('title','')}\n{r.get('url','')}\n{r.get('snippet','')}"
                       for i, r in enumerate(results))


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
        return spill.clip(html_to_text(r.text), min(int(max_chars or 6000), spill.SHOW))   # the rest: read_more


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
