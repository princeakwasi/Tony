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
    user = normalise_user(str(c.get("username") or ""))
    return {"username": user, "lang": str(c.get("lang") or "en-GB-Standard-B"),
            "url": str(c.get("url") or DEFAULT_URL), "approval_after": int(c.get("approval_after_seconds", 120) or 0),
            "reminders": str(c.get("reminders") or "ask").lower()}   # ask = only reminders marked 'call me'; all; off


def normalise_user(u: str) -> str:
    """'akwasi' / '@akwasi' -> '@akwasi'; '+233 24 123 4567' / '0233...' -> '+233241234567' (CallMeBot takes either)."""
    u = (u or "").strip()
    if not u:
        return ""
    digits = re.sub(r"[\s\-()]", "", u)
    if re.fullmatch(r"\+?\d{6,15}", digits):
        if digits.startswith("0"):
            return ""                # a local number ('024...'): the country code can't be guessed
        return digits if digits.startswith("+") else "+" + digits
    return u if u.startswith("@") else "@" + u


LAST: dict = {}             # the last call attempt: when, to whom, and CallMeBot's exact reply (for 'call status')


def ready(cfg: dict) -> bool:
    return bool(settings(cfg)["username"])


def speakable(text: str) -> str:
    t = re.sub(r"https?://\S+", "", text or "")
    t = re.sub(r"[*_`#>\[\]{}|•⚠️✅❌📢📝📊🎓🗓⏰]", "", t)
    t = " ".join(t.split())
    return (t[:MAX_TEXT - 3] + "...") if len(t) > MAX_TEXT else t


BUSY = re.compile(r"two calls?|too many|already (a |in )?(call|queued)|in progress|less than \d+ ?(s|sec|seconds|min)|"
                  r"wait \d+|rate.?limit|one call (per|every)", re.I)
BUSY_DEFAULT = 70            # CallMeBot allows about one call a minute


def busy_seconds(detail: str) -> int:
    """How long to wait before calling again, from CallMeBot's 'busy' answer."""
    m = re.search(r"(\d+)\s*(s|sec|seconds)\b", detail or "", re.I)
    if m:
        return min(300, int(m.group(1)) + 5)
    m = re.search(r"(\d+)\s*(min|minutes?)\b", detail or "", re.I)
    return min(300, int(m.group(1)) * 60 + 5) if m else BUSY_DEFAULT


def call(cfg: dict, text: str, http=None) -> tuple[bool, str]:
    """Ring the user and read `text`. -> (ok, what happened in words). Never raises."""
    s = settings(cfg)
    if not s["username"]:
        return False, "calls aren't set up yet (I need your Telegram @username: say 'set up calls')"
    import httpx
    http = http or httpx
    import time as _t
    LAST.clear()
    LAST.update(at=_t.strftime("%H:%M:%S"), user=s["username"])
    try:
        r = http.get(s["url"], params={"source": "tony", "user": s["username"], "text": speakable(text),
                                      "lang": s["lang"], "rpt": "2"}, timeout=40)
    except Exception as e:
        LAST["reply"] = f"(no answer: {type(e).__name__}: {e})"
        return False, f"couldn't reach the calling service ({type(e).__name__})"
    body = re.sub(r"<[^>]+>", " ", getattr(r, "text", "") or "").lower()
    LAST["reply"] = " ".join(re.sub(r"<[^>]+>", " ", getattr(r, "text", "") or "").split())[:400]
    LAST["status"] = getattr(r, "status_code", "?")
    if BUSY.search(body):
        return False, f"busy: the calling service allows only one call about every minute ({' '.join(body.split())[:120]})"
    if getattr(r, "status_code", 200) >= 400 or re.search(r"not (authori[sz]ed|allowed)|authori[sz]e|error|invalid|"
                                                           r"wait \d+|too many", body):
        hint = (f" (authorise it once: open {AUTH_LINK} in Telegram and press Start)"
                if re.search(r"authori[sz]", body) else "")
        return False, f"the calling service refused: {' '.join(body.split())[:160]}{hint}"
    return True, "called you on Telegram (CallMeBot: " + (LAST.get("reply") or "ok")[:100] + ")"


def call_patiently(cfg: dict, text: str, http=None, sleep=None, tries: int = 3) -> tuple[bool, str]:
    """Call; when the service says it's busy (one call a minute), wait the time it asks and call again."""
    import time
    sleep = sleep or time.sleep
    ok, detail = call(cfg, text, http=http)
    for _ in range(tries - 1):
        if ok or not detail.startswith("busy"):
            break
        sleep(busy_seconds(detail))
        ok, detail = call(cfg, text, http=http)
    return ok, detail


def ring_or_alert(cfg: dict, text: str, notify, voice=None, http=None, sleep=None) -> str:
    """Call (waiting out 'busy'); if that fails, a loud message (and a spoken voice note when possible).
    -> what was done, in words."""
    ok, detail = call_patiently(cfg, text, http=http, sleep=sleep)
    if ok:
        return detail
    notify(f"📞 I tried to call you but {detail}.\n🔔 {text}")
    if voice is not None:
        try:
            voice(text)
        except Exception:
            log.warning("voice-note fallback failed", exc_info=True)
    return f"couldn't call ({detail}); sent a loud message instead"


CHECKLIST = ("If it doesn't ring: 1) send /start to @CallMeBot_txtbot in Telegram (once; it lets CallMeBot call you); "
             "2) Telegram > Settings > Privacy and Security > Calls: allow Everybody (or add CallMeBot as an exception), "
             "otherwise calls from people who aren't your contacts are blocked; 3) wait 2 minutes between tests (one call "
             "a minute); 4) the username must be exactly yours (or use your phone number with +233...).")


def status_text(cfg: dict) -> str:
    s = settings(cfg)
    if not s["username"]:
        return "Calls aren't set up: I need your Telegram @username (or phone number with country code)."
    last = (f"Last try at {LAST['at']} to {LAST['user']}: CallMeBot answered “{LAST.get('reply') or '(nothing)'}”."
            if LAST else "No call has been tried since I started.")
    return f"Calls go to {s['username']} through CallMeBot. {last}\n{CHECKLIST}"
