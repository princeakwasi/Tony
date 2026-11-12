"""Connect Tony to the user's Google account (Calendar, Blogger, AdSense, YouTube) from wherever they are.

Tony sends a sign-in link. Opened on the laptop, it finishes by itself. Opened on a phone, Google ends on an address
only the laptop can open (127.0.0.1...): the user sends that address back and Tony finishes the sign-in. The address
holds a one-time code, so it's caught before any AI model sees it (Agent._intercept_secret) and never remembered.
"""
from __future__ import annotations

import datetime as dt

from .base import Skill, SkillError, report

CONNECT_TRIGGERS = (r"\b(connect|link|reconnect|sign ?in|log ?in|authori[sz]e|hook up|set ?up)\b.{0,40}\b(google|g?mail "
                    r"calendar|calendar|blogger|adsense|youtube)\b|\bgoogle[- ]auth\b|\b(calendar|google)\b.{0,30}\b"
                    r"(connect\w*|link\w*|sign ?in)\b|\bsend (it|the link|me the link)( to me)? here\b")
STATUS_DIRECT = (r"^(?!.*\b(connect (it|me|my)|link (it|my)|sign (me )?in|set (it )?up|reconnect|how (do|can|to))\b)"
                 r".*\b(is|are|am)\b.{0,30}(\b(calendar|google)\b.{0,30}\b(connected|linked|working|set up|hooked up)\b"
                 r"|\b(connected|linked|hooked up)\b.{0,30}\b(calendar|google)\b)")


def _auth(ctx):
    from jarvis.integrations.google_auth import from_config
    return from_config(ctx.config or {})


def calendar_check(cfg: dict) -> str:
    """Plain words: can Tony read the calendar right now?"""
    from jarvis.integrations import gcal
    if not gcal.has_access(cfg):
        return ""
    now = dt.datetime.now().astimezone()
    try:
        evs = gcal.list_events(cfg, now, now + dt.timedelta(days=7))
    except gcal.CalendarError as e:
        return f"PROBLEM: {e}"
    return f"OK: {len(evs)} event{'' if len(evs) == 1 else 's'} in the next 7 days"


def enable_api_link(ctx) -> str:
    pid = _auth(ctx).project_id()
    return ("https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"
            + (f"?project={pid}" if pid else ""))


def status_text(ctx) -> str:
    from jarvis.integrations import gcal
    from jarvis.integrations.google_auth import GoogleAuthError
    cfg = ctx.config or {}
    a = _auth(ctx)
    if not a.secret_path.is_file():
        return ("No: I'm not connected to any Google account on this computer (the Google app file "
                f"{a.secret_path} isn't there, the one-time Blogger setup).")
    if not a.token_path.is_file():
        return "No: I'm not signed in to Google yet. Say 'connect my Google calendar' and I'll send you a sign-in link."
    if not gcal.has_access(cfg):
        return ("Not your calendar yet: I'm signed in to Google for Blogger, but that sign-in didn't include Calendar "
                "(Calendar came in a later update). Say 'connect my Google calendar' and I'll send you a new sign-in "
                "link; it takes a minute on your phone.")
    try:
        a.access_token()
    except GoogleAuthError as e:
        return f"No: {e}"
    got = calendar_check(cfg)
    if got.startswith("OK"):
        return f"Yes: I'm connected to your Google Calendar ({got[4:]})."
    if "turned off" in got:
        return ("Almost: you're signed in with Calendar allowed, but the Google Calendar API is switched off in your "
                f"Google Cloud project. Turn it on here (one tap on 'Enable'): {enable_api_link(ctx)} . Nothing else "
                "is needed after that.")
    return f"Not working right now: {got[9:]}"


def finish_from_chat(cfg: dict, text: str) -> str | None:
    """The user pasted the address Google ended on: finish the sign-in. -> the reply (None: not a sign-in address)."""
    from jarvis.integrations.google_auth import GoogleAuthError, from_config, looks_like_redirect
    if not looks_like_redirect(text):
        return None
    try:
        if not from_config(cfg).finish_remote_login(text):
            return None
    except GoogleAuthError as e:
        return f"That didn't connect: {e}."
    return connected_message(cfg)


def connected_message(cfg: dict) -> str:
    from types import SimpleNamespace
    got = calendar_check(cfg)
    ctx = SimpleNamespace(config=cfg)
    if got.startswith("OK"):
        return (f"✅ Connected to your Google account. I can see your calendar now ({got[4:]}), and Blogger keeps "
                "working as before. Ask me 'what's on my calendar this week?' any time.")
    if "turned off" in got:
        return ("✅ Signed in to Google with Calendar allowed. One last step: the Google Calendar API is switched off in "
                f"your Google Cloud project. Open this and tap 'Enable': {enable_api_link(ctx)} . Then ask me "
                "'what's on my calendar?' (no new sign-in needed).")
    if not got:
        return ("Signed in to Google, but Calendar wasn't allowed (its box wasn't ticked). Say 'connect my Google "
                "calendar' again and tick every box on Google's page.")
    return f"Signed in to Google, but the calendar check failed: {got[9:]}"


class ConnectGoogle(Skill):
    name = "connect_google"
    description = ("Connect (or reconnect) Tony to the user's Google account: Calendar, Blogger, AdSense, YouTube. Sends "
                   "them a sign-in link they can open on their PHONE (Telegram) or the laptop; Tony finishes it "
                   "himself. Use for 'connect my calendar', 'send me the link here', and whenever a Google sign-in is "
                   "missing or expired. Never run 'jarvis google-auth' in a shell or send them to Cloud Console menus.")
    keywords = "connect google calendar sign in link authorize gmail account blogger youtube reconnect expired google-auth"
    triggers = CONNECT_TRIGGERS
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis.integrations.google_auth import GoogleAuthError, PENDING_MINUTES
        a = _auth(self.ctx)
        try:
            url = a.start_remote_login()
        except GoogleAuthError as e:
            raise SkillError(f"{e}. The Google app file is set up once on the laptop (README: 'Blog automation "
                             "setup'); tell the user that plainly.") from e
        return report(
            "🔗 Let's connect your Google account (Calendar, plus Blogger as before). On your phone or the laptop:\n\n"
            f"1. If you haven't yet, turn on the Calendar API (tap 'Enable'): {enable_api_link(self.ctx)}\n\n"
            f"2. Open this sign-in link, pick your Google account, and allow everything (tick every box, including "
            f"Calendar). If Google warns the app isn't verified, tap 'Advanced' then 'Go to …': it's your own app.\n"
            f"{url}\n\n"
            "3. On a phone, Google then shows a page that \"can't be reached\" (127.0.0.1). That's expected: copy the "
            "whole address from the address bar and send it to me here. On the laptop it finishes by itself.\n\n"
            f"The link works for {PENDING_MINUTES} minutes. The address you send back holds a one-time code: I use it "
            "straight away and don't keep it in our chat or send it to any AI model.")


class GoogleConnectionStatus(Skill):
    name = "google_connection_status"
    description = "Whether Tony is connected to the user's Google Calendar (and Google account) right now, checked for real."
    keywords = "is calendar connected linked google account status working"
    direct = STATUS_DIRECT
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        return status_text(self.ctx)
