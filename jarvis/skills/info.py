from __future__ import annotations

import datetime as dt
import socket
import time
import xml.etree.ElementTree as ET

from ._http import get_json, get_text
from .base import Skill, SkillError
from .web import html_to_text

ATOM = "{http://www.w3.org/2005/Atom}"


class Dictionary(Skill):
    name = "dictionary"
    description = "English dictionary: definitions, pronunciation, part of speech, examples and synonyms of a word."
    keywords = "define definition meaning word means synonym pronounce pronunciation spell"
    parameters = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}

    def run(self, word: str) -> str:
        try:
            data = get_json(f"https://api.dictionaryapi.dev/api/v2/entries/en/{word.strip().lower()}")
        except SkillError as e:
            if "404" in str(e):
                raise SkillError(f"no dictionary entry for '{word}'") from e
            raise
        e = data[0]
        lines = [e["word"] + (f"  {e['phonetic']}" if e.get("phonetic") else "")]
        syns: list[str] = []
        for m in e.get("meanings", [])[:4]:
            for i, d in enumerate(m.get("definitions", [])[:3], 1):
                lines.append(f"  ({m['partOfSpeech']}) {i}. {d['definition']}" + (f'  e.g. "{d["example"]}"' if d.get("example") else ""))
            syns += m.get("synonyms", [])
        if syns:
            lines.append("Synonyms: " + ", ".join(dict.fromkeys(syns[:10])))
        return "\n".join(lines)


class PublicHolidays(Skill):
    name = "public_holidays"
    description = "Public/bank holidays for a country and year, or the next upcoming ones."
    keywords = "public holiday holidays bank day off national"
    parameters = {
        "type": "object",
        "properties": {
            "country_code": {"type": "string", "description": "ISO 2-letter code, e.g. GH, US, GB; default from config user.country"},
            "year": {"type": "integer"},
            "upcoming_only": {"type": "boolean", "default": True},
        },
    }

    def run(self, country_code: str = "", year: int | None = None, upcoming_only: bool = True) -> str:
        cc = (country_code or self.ctx.config.get("user", {}).get("country", "")).strip().upper()
        if len(cc) != 2:
            raise SkillError("need a 2-letter country code (or set user.country in config)")
        today = dt.date.today()
        years = [year] if year else [today.year, today.year + 1]
        out = []
        for y in years:
            try:
                out += get_json(f"https://date.nager.at/api/v3/PublicHolidays/{y}/{cc}")
            except SkillError as e:
                raise SkillError(f"no holiday data for {cc} ({e}); the source may not cover this country") from e
        if upcoming_only and not year:
            out = [h for h in out if h["date"] >= today.isoformat()][:10]
        if not out:
            return f"No holidays found for {cc}."
        return "\n".join(f"{h['date']} ({dt.date.fromisoformat(h['date']):%a}): {h['localName']}"
                         + (f" / {h['name']}" if h["name"] != h["localName"] else "") for h in out)


class NetworkStatus(Skill):
    name = "network_status"
    description = "Check the internet connection: online or not, latency, local and public IP address."
    keywords = "internet connection wifi online offline network ip address slow ping latency"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        lines = []
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))  # no packets sent; picks the outbound interface
            lines.append(f"Local IP: {s.getsockname()[0]}")
            s.close()
        except OSError:
            lines.append("Local IP: unknown (no network interface up?)")
        times = []
        for host in ("1.1.1.1", "8.8.8.8"):
            t0 = time.monotonic()
            try:
                socket.create_connection((host, 443), timeout=3).close()
                times.append((time.monotonic() - t0) * 1000)
            except OSError:
                pass
        if not times:
            return "\n".join(lines + ["Internet: OFFLINE (can't reach 1.1.1.1 or 8.8.8.8)"])
        lines.append(f"Internet: online, latency ~{min(times):.0f} ms")
        try:
            lines.append(f"Public IP: {get_json('https://api.ipify.org', {'format': 'json'}, timeout=5)['ip']}")
        except Exception:
            lines.append("Public IP: unavailable")
        return "\n".join(lines)


class ArxivSearch(Skill):
    name = "arxiv_search"
    description = "Search arXiv for scientific/academic research papers (physics, CS, AI, maths, biology...). Returns titles, authors, abstracts, links."
    keywords = "paper papers research academic arxiv study scientific journal publication"
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}, "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                       "sort": {"type": "string", "enum": ["relevance", "newest"], "default": "relevance"}},
        "required": ["query"],
    }

    def run(self, query: str, max_results: int = 5, sort: str = "relevance") -> str:
        xml = get_text("https://export.arxiv.org/api/query", {
            "search_query": f"all:{query}", "max_results": max_results,
            "sortBy": "submittedDate" if sort == "newest" else "relevance", "sortOrder": "descending"})
        entries = ET.fromstring(xml).findall(f"{ATOM}entry")
        if not entries:
            return "No papers found."
        out = []
        for e in entries:
            authors = [a.findtext(f"{ATOM}name") for a in e.findall(f"{ATOM}author")]
            out.append(f"- {' '.join(e.findtext(f'{ATOM}title', '').split())} ({e.findtext(f'{ATOM}published', '')[:10]})\n"
                       f"  {', '.join(authors[:4])}{' et al.' if len(authors) > 4 else ''}\n"
                       f"  {' '.join(e.findtext(f'{ATOM}summary', '').split())[:400]}\n  {e.findtext(f'{ATOM}id', '')}")
        return "\n".join(out)


def parse_feed(xml: str, limit: int) -> tuple[str, list[dict]]:
    root = ET.fromstring(xml)
    items = []
    if root.tag == f"{ATOM}feed":
        title = root.findtext(f"{ATOM}title", "")
        for e in root.findall(f"{ATOM}entry")[:limit]:
            link = e.find(f"{ATOM}link")
            items.append({"title": e.findtext(f"{ATOM}title", ""), "link": link.get("href", "") if link is not None else "",
                          "date": e.findtext(f"{ATOM}updated", "") or e.findtext(f"{ATOM}published", ""),
                          "summary": e.findtext(f"{ATOM}summary", "") or e.findtext(f"{ATOM}content", "")})
    else:
        ch = root.find("channel")
        if ch is None:
            raise SkillError("not an RSS or Atom feed")
        title = ch.findtext("title", "")
        for it in ch.findall("item")[:limit]:
            items.append({"title": it.findtext("title", ""), "link": it.findtext("link", ""),
                          "date": it.findtext("pubDate", ""), "summary": it.findtext("description", "")})
    return title, items


class ReadRss(Skill):
    name = "read_rss"
    description = "Read the latest posts from an RSS/Atom feed URL (blogs, news sites, podcasts, YouTube channels)."
    keywords = "rss feed atom blog posts podcast subscribe latest from site"
    parameters = {
        "type": "object",
        "properties": {"url": {"type": "string"}, "max_items": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10}},
        "required": ["url"],
    }

    def run(self, url: str, max_items: int = 10) -> str:
        try:
            title, items = parse_feed(get_text(url), max_items)
        except ET.ParseError as e:
            raise SkillError(f"couldn't parse feed: {e}") from e
        if not items:
            return f"{title}: no items."
        return f"{title}\n" + "\n".join(
            f"- {i['title'].strip()} ({i['date'][:25]})\n  {html_to_text(i['summary'])[:200] if i['summary'] else ''}\n  {i['link']}"
            for i in items)
