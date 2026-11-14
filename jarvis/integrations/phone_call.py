"""Tony rings the user on Telegram (a real voice call that reads a message aloud) for reminders that matter and for
approvals that wait too long.

Telegram bots can't start calls, so the call goes through CallMeBot (callmebot.com), a free service for personal use
that calls YOUR Telegram account and speaks the text. One-time setup: the user authorises CallMeBot once in Telegram
(open https://t.me/CallMeBot_txtbot and press Start) and gives Tony their @username. The message text is sent to
CallMeBot to be spoken, so Tony keeps call texts short and never puts secrets in them.
If a call can't be made, Tony falls back to a loud Telegram message plus a spoken voice note.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

DEFAULT_URL = "https://api.callmebot.com/start.php"
AUTH_LINK = "https://t.me/CallMeBot_txtbot"
MAX_TEXT = 240


def settings(cfg: dict) -> dict:
    c = ((cfg or {}).get("telegram") or {}).get("call") or {}
    user = str(c.get("username") or "").strip()
    if user and not user.startswith("@") and not user.isdigit():
        user = "@" + user
    return {"username": user, "lang": str(c.get("lang") or "en-GB-Standard-B"),
            "url": str(c.get("url") or DEFAULT_URL), "approval_after": int(c.get("approval_after_seconds", 120) or 0),
            "reminders": str(c.get("reminders") or "ask").lower()}   # ask = only reminders marked 'call me'; all; off


def ready(cfg: dict) -> bool:
    return bool(settings(cfg)["username"])


def speakable(text: str) -> str:
    t = re.sub(r"https?://\S+", "", text or "")
    t = re.sub(r"[*_`#>\[\]{}|•⚠️✅❌📢📝📊🎓🗓⏰]", "", t)
    t = " ".join(t.split())
    return (t[:MAX_TEXT - 3] + "...") if len(t) > MAX_TEXT else t


def call(cfg: dict, text: str, http=None) -> tuple[bool, str]:
    """Ring the user and read `text`. -> (ok, what happened in words). Never raises."""
    s = settings(cfg)
    if not s["username"]:
        return False, "calls aren't set up yet (I need your Telegram @username: say 'set up calls')"
    import httpx
    http = http or httpx
    try:
        r = http.get(s["url"], params={"source": "tony", "user": s["username"], "text": speakable(text),
                                      "lang": s["lang"], "rpt": "2"}, timeout=40)
    except Exception as e:
        return False, f"couldn't reach the calling service ({type(e).__name__})"
    body = re.sub(r"<[^>]+>", " ", getattr(r, "text", "") or "").lower()
    if getattr(r, "status_code", 200) >= 400 or re.search(r"not (authori[sz]ed|allowed)|authori[sz]e|error|invalid|"
                                                           r"wait \d+|too many", body):
        hint = (f" (authorise it once: open {AUTH_LINK} in Telegram and press Start)"
                if re.search(r"authori[sz]", body) else "")
        return False, f"the calling service refused: {' '.join(body.split())[:160]}{hint}"
    return True, "called you on Telegram"


def ring_or_alert(cfg: dict, text: str, notify, voice=None, http=None) -> str:
    """Call; if that fails, a loud message (and a spoken voice note when possible). -> what was done, in words."""
    ok, detail = call(cfg, text, http=http)
    if ok:
        return detail
    notify(f"📞 I tried to call you but {detail}.\n🔔 {text}")
    if voice is not None:
        try:
            voice(text)
        except Exception:
            log.warning("voice-note fallback failed", exc_info=True)
    return f"couldn't call ({detail}); sent a loud message instead"
