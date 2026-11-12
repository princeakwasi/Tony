"""Google Calendar through the same Google sign-in Tony uses for Blogger (no extra keys).

One-time: turn on 'Google Calendar API' in the Google Cloud project, then run `jarvis google-auth` again and allow
Calendar. Tony then reads your real appointments (morning brief, planning, every conversation) and adds events.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

import httpx

API = "https://www.googleapis.com/calendar/v3"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
_CACHE: dict[str, Any] = {"at": 0.0, "key": "", "events": []}


class CalendarError(RuntimeError):
    pass


def has_access(cfg: dict) -> bool:
    """Signed in to Google AND the sign-in includes Calendar."""
    g = cfg.get("google") or {}
    p = Path(str(g.get("token", "~/.jarvis/google_token.json"))).expanduser()
    try:
        return "calendar" in json.loads(p.read_text()).get("scope", "")
    except (OSError, ValueError):
        return False


def _headers(cfg: dict) -> dict[str, str]:
    from jarvis.integrations.google_auth import from_config
    try:
        return from_config(cfg).headers()
    except CalendarError:
        raise
    except Exception as e:   # not signed in / sign-in expired: a plain fix, not a crash
        raise CalendarError(f"Tony isn't signed in to Google Calendar ({e}). Fix: use connect_google (it sends the "
                            "user a sign-in link)") from e


def _check(r: httpx.Response) -> dict:
    if r.status_code in (200, 201, 204):
        return r.json() if r.content else {}
    try:
        msg = r.json().get("error", {}).get("message", "")
    except ValueError:
        msg = r.text[:200]
    if r.status_code == 403 and ("not been used" in msg or "disabled" in msg):
        raise CalendarError("the Google Calendar API is turned off: turn on 'Google Calendar API' in your Google Cloud "
                            "project (the one used for Blogger), then try again")
    if r.status_code in (401, 403):
        raise CalendarError("Tony isn't allowed into your calendar yet: use connect_google (it sends the user a sign-in "
                            "link) and they allow Calendar")
    raise CalendarError(f"Google Calendar said {r.status_code}: {msg}")


def _when(item: dict) -> tuple[dt.datetime, bool]:
    if "dateTime" in item:
        return dt.datetime.fromisoformat(item["dateTime"].replace("Z", "+00:00")).astimezone(), False
    d = dt.date.fromisoformat(item["date"])
    return dt.datetime.combine(d, dt.time.min).replace(tzinfo=dt.datetime.now().astimezone().tzinfo), True


def list_events(cfg: dict, start: dt.datetime, end: dt.datetime, http=None, cache_seconds: float = 0) -> list[dict]:
    http = http or httpx
    key = f"{start.isoformat()}|{end.isoformat()}"
    if cache_seconds and _CACHE["key"] == key and time.time() - _CACHE["at"] < cache_seconds:
        return _CACHE["events"]
    r = http.get(f"{API}/calendars/primary/events", headers=_headers(cfg), timeout=20, params={
        "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true", "orderBy": "startTime",
        "maxResults": 100})
    out = []
    for ev in _check(r).get("items", []):
        if ev.get("status") == "cancelled":
            continue
        s, all_day = _when(ev.get("start", {}))
        e, _ = _when(ev.get("end", {})) if ev.get("end") else (s, all_day)
        out.append({"id": ev.get("id", ""), "title": ev.get("summary", "(no title)"), "start": s, "end": e,
                    "all_day": all_day, "location": ev.get("location", ""), "link": ev.get("htmlLink", "")})
    _CACHE.update(at=time.time(), key=key, events=out)
    return out


def add_event(cfg: dict, title: str, start: dt.datetime, end: dt.datetime | None = None, all_day: bool = False,
              location: str = "", description: str = "", remind_minutes: int | None = 30, http=None) -> dict:
    http = http or httpx
    if all_day:
        d = start.date()
        body: dict[str, Any] = {"start": {"date": d.isoformat()},
                                "end": {"date": ((end.date() if end else d) + dt.timedelta(days=1)).isoformat()}}
    else:
        end = end or start + dt.timedelta(hours=1)
        body = {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}
    body["summary"] = title
    if location:
        body["location"] = location
    if description:
        body["description"] = description
    if remind_minutes is not None and not all_day:
        body["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": int(remind_minutes)}]}
    ev = _check(http.post(f"{API}/calendars/primary/events", headers=_headers(cfg), json=body, timeout=20))
    _CACHE["at"] = 0.0
    return ev


def delete_event(cfg: dict, event_id: str, http=None) -> None:
    http = http or httpx
    _check(http.delete(f"{API}/calendars/primary/events/{event_id}", headers=_headers(cfg), timeout=20))
    _CACHE["at"] = 0.0


def fmt(ev: dict) -> str:
    when = "all day" if ev["all_day"] else f"{ev['start']:%H:%M}-{ev['end']:%H:%M}"
    return f"{ev['title']} ({when})" + (f" @ {ev['location']}" if ev.get("location") else "")
