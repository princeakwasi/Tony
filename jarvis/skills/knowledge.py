"""Reference lookups: Wikipedia, news headlines, currency rates."""
from __future__ import annotations

import time

from ._http import get_json
from .base import Skill, SkillError


class Wikipedia(Skill):
    name = "wikipedia"
    keywords = "biography history person who was born explain definition encyclopedia"
    description = "Look up an encyclopedia summary of a person, place, concept, event or thing on Wikipedia."
    parameters = {
        "type": "object",
        "properties": {"topic": {"type": "string"}, "lang": {"type": "string", "default": "en", "description": "language code"}},
        "required": ["topic"],
    }

    def run(self, topic: str, lang: str = "en") -> str:
        base = f"https://{lang}.wikipedia.org"
        hits = get_json(f"{base}/w/api.php", {
            "action": "query", "list": "search", "srsearch": topic, "srlimit": 3, "format": "json",
        }).get("query", {}).get("search", [])
        if not hits:
            raise SkillError(f"no Wikipedia article found for '{topic}'")
        title = hits[0]["title"]
        s = get_json(f"{base}/api/rest_v1/page/summary/{title.replace(' ', '_')}")
        others = ", ".join(h["title"] for h in hits[1:])
        url = s.get("content_urls", {}).get("desktop", {}).get("page", "")
        return f"{s.get('title', title)}\n{s.get('extract', '')}\n{url}" + (f"\n(Other matches: {others})" if others else "")


class News(Skill):
    name = "news"
    keywords = "headlines today latest happening"
    description = "Latest news headlines on a topic, or top world news if no topic. Returns headline, source, date, link."
    parameters = {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "default": ""},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 15, "default": 8},
        },
    }

    def run(self, topic: str = "", max_results: int = 8) -> str:
        try:
            from ddgs import DDGS
            items = list(DDGS().news(topic or "top world news today", max_results=max_results))
        except Exception as e:
            raise SkillError(f"news search failed: {e}") from e
        if not items:
            return "No news found."
        return "\n\n".join(
            f"- {n.get('title','')} ({n.get('source','')}, {str(n.get('date',''))[:10]})\n  {n.get('body','')[:200]}\n  {n.get('url','')}"
            for n in items
        )


class CurrencyConvert(Skill):
    name = "currency_convert"
    keywords = "exchange rate money dollars euros pounds cedis naira yen convert"
    description = "Convert money between currencies at today's exchange rate, e.g. USD to GHS, EUR to GBP."
    parameters = {
        "type": "object",
        "properties": {
            "amount": {"type": "number"},
            "from_currency": {"type": "string", "description": "ISO code, e.g. USD"},
            "to_currency": {"type": "string", "description": "ISO code, e.g. GHS"},
        },
        "required": ["amount", "from_currency", "to_currency"],
    }
    _cache: dict[str, tuple[float, dict]] = {}
    TTL = 3600

    def rates(self, base: str) -> tuple[dict, str]:
        hit = self._cache.get(base)
        if hit and time.time() - hit[0] < self.TTL:
            return hit[1]["rates"], hit[1].get("time_last_update_utc", "")
        d = get_json(f"https://open.er-api.com/v6/latest/{base}")
        if d.get("result") != "success":
            raise SkillError(f"unknown currency '{base}'")
        self._cache[base] = (time.time(), d)
        return d["rates"], d.get("time_last_update_utc", "")

    def run(self, amount: float, from_currency: str, to_currency: str) -> str:
        f, t = from_currency.strip().upper(), to_currency.strip().upper()
        rates, updated = self.rates(f)
        if t not in rates:
            raise SkillError(f"unknown currency '{t}'")
        r = rates[t]
        return f"{amount:,.2f} {f} = {amount * r:,.2f} {t} (rate {r:.4f}, updated {updated})"
