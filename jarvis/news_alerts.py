"""News alerts: "tell me when there's news about the cedi / Attijariwafa / Ghana elections".

Each alert is a topic checked every few hours (6 by default). New stories (ones not seen before) are sent to the user
(Telegram / dashboard / laptop) with their links; stories already there when the alert was set aren't sent, so the
first message is real news. Headlines come from the same news search as the `news` tool, with Google News' public RSS
feed as the backup. Kept in memory (key news_alerts)."""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import Callable
from urllib.parse import quote_plus
from xml.etree import ElementTree

import httpx

log = logging.getLogger(__name__)

KEY = "news_alerts"
SEEN_MAX = 300                    # remembered story links per alert
SEND_MAX = 5                      # stories per message
GOOGLE_NEWS = "https://news.google.com/rss/search?q={q}&hl=en-GH&gl=GH&ceid=GH:en"
_clock = time.time


def load(memory) -> list[dict]:
    try:
        rows = json.loads(memory.kv_get(KEY, "[]") or "[]")
        return rows if isinstance(rows, list) else []
    except (ValueError, AttributeError):
        return []


def save(memory, rows: list[dict]) -> None:
    memory.kv_set(KEY, json.dumps(rows, ensure_ascii=False))


def hours(h) -> float:
    try:
        return max(1.0, min(float(h or 6), 72.0))
    except (TypeError, ValueError):
        return 6.0


def every(h: float) -> str:
    return f"every {h:g} hour" + ("" if h == 1 else "s")


def _key(story: dict) -> str:
    url = str(story.get("url") or "").split("?")[0].rstrip("/")
    return url or re.sub(r"\W+", " ", str(story.get("title") or "")).strip().lower()


def _ddgs(topic: str, n: int) -> list[dict]:
    from ddgs import DDGS
    return [{"title": s.get("title", ""), "source": s.get("source", ""), "date": str(s.get("date", ""))[:10],
             "url": s.get("url", "")} for s in DDGS().news(topic, max_results=n, timelimit="w")]


def _google(topic: str, n: int) -> list[dict]:
    r = httpx.get(GOOGLE_NEWS.format(q=quote_plus(topic)), timeout=15, follow_redirects=True,
                  headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    out = []
    for item in ElementTree.fromstring(r.content).iter("item"):
        title = (item.findtext("title") or "").strip()
        src = (item.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        out.append({"title": title, "source": src, "date": (item.findtext("pubDate") or "")[:16],
                    "url": (item.findtext("link") or "").strip()})
        if len(out) >= n:
            break
    return out


def headlines(topic: str, n: int = 10) -> list[dict]:
    """The latest stories on a topic: the news search, else Google News. -> [] when both fail."""
    for fn in (_ddgs, _google):
        try:
            got = [s for s in fn(topic, n) if s.get("title")]
            if got:
                return got
        except Exception as e:                          # noqa: BLE001 - the backup gets its turn
            log.info("news alerts: %s failed for %r: %s", fn.__name__, topic, e)
    return []


def add(memory, topic: str, every_hours=6) -> dict:
    topic = " ".join((topic or "").split())[:120]
    rows = load(memory)
    for r in rows:
        if r["topic"].lower() == topic.lower():
            r["every_hours"] = hours(every_hours)
            r["next_at"] = _clock() + r["every_hours"] * 3600
            save(memory, rows)
            return r
    h = hours(every_hours)
    seen = [_key(s) for s in headlines(topic, 15)]     # what's out already isn't "new"
    row = {"id": uuid.uuid4().hex[:6], "topic": topic, "every_hours": h, "next_at": _clock() + h * 3600,
           "seen": seen[-SEEN_MAX:], "sent": 0, "created": _clock()}
    rows.append(row)
    save(memory, rows)
    return row


def stop(memory, which: str = "") -> list[dict]:
    """Stop alerts matching `which` (an id or words of the topic; '' / 'all' = every one). -> the stopped ones."""
    want = (which or "").strip().lower()
    rows = load(memory)
    gone = [r for r in rows if want in ("", "all", "everything") or want == r["id"] or want in r["topic"].lower()
            or r["topic"].lower() in want]
    save(memory, [r for r in rows if r not in gone])
    return gone


def describe(memory) -> str:
    rows = load(memory)
    if not rows:
        return "No news alerts set."
    return "News alerts:\n" + "\n".join(f"- [{r['id']}] “{r['topic']}”, checked {every(r['every_hours'])} "
                                        f"({r.get('sent', 0)} stories sent so far)" for r in rows)


def message(topic: str, stories: list[dict]) -> str:
    lines = [f"📰 New on “{topic}”:"]
    for s in stories[:SEND_MAX]:
        extra = ", ".join(x for x in (s.get("source"), s.get("date")) if x)
        lines.append(f"• {s['title']}" + (f" ({extra})" if extra else "") + (f"\n  {s['url']}" if s.get("url") else ""))
    if len(stories) > SEND_MAX:
        lines.append(f"…and {len(stories) - SEND_MAX} more.")
    return "\n".join(lines)


def run_due(memory, notify: Callable[[str], None]) -> int:
    """Check every alert that's due (called every minute by the runtime). -> how many were checked."""
    rows = load(memory)
    now, checked = _clock(), 0
    for r in rows:
        if r.get("next_at", 0) > now:
            continue
        checked += 1
        r["next_at"] = now + hours(r.get("every_hours")) * 3600
        stories = headlines(r["topic"], 15)
        seen = set(r.get("seen") or [])
        new = [s for s in stories if _key(s) not in seen]
        if new:
            try:
                notify(message(r["topic"], new))
                r["sent"] = r.get("sent", 0) + len(new)
            except Exception:
                log.exception("news alert couldn't be sent")
                continue                                  # not marked seen: sent next time
        r["seen"] = (list(r.get("seen") or []) + [_key(s) for s in new])[-SEEN_MAX:]
    if checked:
        save(memory, rows)
    return checked
