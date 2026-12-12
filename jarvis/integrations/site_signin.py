"""Tony signs in to Google (Blogger), Facebook and X in his own browser window by himself.

He opens the site's sign-in page and works through it step by step: the email/username, the password, the account
chooser. When the site wants proof it's really the user, he tells them exactly what it asks: the number Google shows
for the phone prompt ("tap 47 on your phone"), a code that was texted or emailed (they type it back to him), or an
approval on another device. Anything he can't do is said plainly, with a picture of the page.

Passwords and codes:
- asked for with channels.ask_secret: on Telegram the user's message is deleted at once, on the dashboard it's a
  password box. They go straight from that answer into the page. They never enter the conversation, the memory, the
  logs or an AI model, and nothing here returns or logs them.
- not kept unless the user saved one on purpose (jarvis secret GOOGLE_SIGNIN_PASSWORD etc.): a sign-in lasts months,
  so asking that rare time is safer than a password sitting in a file.
- the email/username is kept in ~/.jarvis/env after the first time (local only), so it isn't asked again.

Google sometimes refuses any sign-in from a browser that another program controls ("This browser or app may not be
secure"). Tony can't get past that by himself: he says so, and the user signs in by hand once in that window."""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

SITES: dict[str, dict] = {
    "google": {"name": "Google (Blogger)",
               "start": "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fwww.blogger.com%2F",
               "login": r"accounts\.google\.com|blogger\.com/about", "user_env": "GOOGLE_SIGNIN_EMAIL", "pass_env": "GOOGLE_SIGNIN_PASSWORD",
               "user_ask": "your Google email address (the one your Blogger is on)"},
    "facebook": {"name": "Facebook", "start": "https://www.facebook.com/login/",
                 "login": r"facebook\.com/(login|checkpoint|two_step_verification|recover|auth_platform)",
                 "user_env": "FACEBOOK_SIGNIN_EMAIL", "pass_env": "FACEBOOK_SIGNIN_PASSWORD",
                 "user_ask": "the email address or phone number you sign in to Facebook with"},
    "x": {"name": "X", "start": "https://x.com/i/flow/login", "login": r"x\.com/(i/flow/login|login|account/access)",
          "user_env": "X_SIGNIN_USERNAME", "pass_env": "X_SIGNIN_PASSWORD",
          "user_ask": "your X username (or the email you sign in to X with)"},
}
ALIASES = {"blogger": "google", "gmail": "google", "youtube": "google", "google": "google", "fb": "facebook",
           "facebook": "facebook", "x": "x", "twitter": "x"}

PHONE_WAIT = 180      # seconds to wait for the user to approve on their phone
CODE_WAIT = 300       # seconds to wait for a code / password from the user
MAX_STEPS = 14

# What a page says, in the words the sites use
REJECTED = re.compile(r"browser or app may not be secure|couldn.?t sign you in|this browser isn.?t supported|"
                      r"try using a different browser", re.I)
WRONG_PASSWORD = re.compile(r"wrong password|password (you entered|was) (is )?incorrect|incorrect password|"
                            r"the password that you.?ve entered is incorrect", re.I)
NO_ACCOUNT = re.compile(r"couldn.?t find your google account|enter a valid email|the email (address|or mobile number) "
                        r"you entered isn.?t connected|sorry, we could not find your account", re.I)
PHONE_PROMPT = re.compile(r"check your (phone|device|notifications)|tap .{0,40}on your phone|google sent a notification|"
                          r"open the .{0,40}app on|approve (the|this) (sign.?in|login)|waiting for approval|"
                          r"on another device", re.I)
CHOOSE_WAY = re.compile(r"choose how you want to sign in|try another way|choose a way to|verify it.?s you", re.I)
UNUSUAL = re.compile(r"enter your phone number or (user ?name|email)|unusual login activity", re.I)
# the "add a passkey / recovery phone / simplify your sign-in" screens after a sign-in: skipped, never answered
SKIPPABLE = re.compile(r"passkey|recovery (phone|email)|protect your account|simplify (how you|your) sign|"
                       r"save (your )?login (info|information)|remember (this|your) (browser|password)|"
                       r"turn on notifications|confirm your recovery", re.I)
SKIP_LABELS = ("Not now", "Skip", "Remind me later", "Cancel", "Not Now", "No thanks")
SIGNED_OUT = re.compile(r"\b(sign in|log in|sign up|create (new )?account)\b", re.I)
CAPTCHA_WORDS = re.compile(r"type the text you hear or see|confirm you.?re not a robot|i.?m not a robot", re.I)


@dataclass
class Snap:
    """What the sign-in page shows (field COUNTS only: never what's typed in them)."""
    url: str = ""
    title: str = ""
    text: str = ""
    email: int = 0
    password: int = 0
    code: int = 0
    accounts: list = field(default_factory=list)
    captcha: int = 0


@dataclass
class Result:
    ok: bool
    message: str                     # what happened / what's left, for the user (never a password or code)
    steps: list = field(default_factory=list)


def site_key(name: str) -> str | None:
    n = re.sub(r"[^a-z]", "", (name or "").lower())
    return ALIASES.get(n) or next((v for k, v in ALIASES.items() if k in n), None)


def tap_number(text: str) -> str:
    """The number Google shows for 'tap the matching number on your phone' (a line with just 1-3 digits)."""
    m = re.search(r"\btap\s+(\d{1,3})\b", text or "", re.I)
    if m:
        return m.group(1)
    for line in (text or "").splitlines():
        if re.fullmatch(r"\s*\d{1,3}\s*", line):
            return line.strip()
    return ""


def where_code_went(text: str) -> str:
    """The page's own words about where it sent the code ('A text message with a 6-digit code was sent to •••• 42')."""
    for line in (text or "").splitlines():
        if re.search(r"\b(sent|send|texted|emailed|authenticator|code)\b", line, re.I) and 8 < len(line) < 200:
            return " ".join(line.split())
    return ""


def state(site: str, s: Snap) -> str:
    """Which step the sign-in is at."""
    login = re.search(SITES[site]["login"], s.url or "", re.I)
    if site == "x" and re.search(r"x\.com/home\b", s.url or ""):
        return "done"
    if (s.url.startswith(("http://", "https://")) and not login and not s.password and not s.email and not s.code
            and not (site == "x" and SIGNED_OUT.search(s.text))):
        return "done"
    if REJECTED.search(s.text):
        return "rejected"
    if WRONG_PASSWORD.search(s.text) and s.password:
        return "wrong_password"
    if NO_ACCOUNT.search(s.text):
        return "no_account"
    if s.captcha or CAPTCHA_WORDS.search(s.text):
        return "captcha"
    if s.password:
        return "password"
    if s.code:
        return "unusual" if site == "x" and UNUSUAL.search(s.text) else "code"
    if PHONE_PROMPT.search(s.text):
        return "phone"
    if s.accounts:
        return "choose_account"
    if s.email:
        return "unusual" if site == "x" and UNUSUAL.search(s.text) else "email"
    if CHOOSE_WAY.search(s.text):
        return "choose_way"
    if SKIPPABLE.search(s.text):
        return "skip"
    return "unknown"


class Driver:
    """The page operations the sign-in needs, on Tony's real browser (Playwright, on the browser's own thread)."""

    FIELDS = {
        "email": 'input[type=email], input#identifierId, input[name=identifier], input#email, input[name=email], '
                 'input[autocomplete=username], input[name=text]',
        "password": 'input[type=password]',
        "code": 'input[type=tel], input[name=totpPin], input[name=idvPin], input[name=Pin], '
                'input[autocomplete=one-time-code], input#approvals_code, input[data-testid=ocfEnterTextTextInput], '
                'input[name=text]',
    }
    SNAP_JS = r"""(sel) => {
      const vis = el => !!el && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                        && getComputedStyle(el).visibility !== 'hidden';
      const n = s => Array.from(document.querySelectorAll(s)).filter(vis).length;
      const accounts = Array.from(document.querySelectorAll('[data-identifier], [data-email]')).filter(vis)
                        .map(e => e.getAttribute('data-identifier') || e.getAttribute('data-email'));
      return {url: location.href, title: document.title,
              text: (document.body ? document.body.innerText : '').slice(0, 4000),
              email: n(sel.email), password: n(sel.password), code: n(sel.code), accounts,
              captcha: n('img#captchaimg, iframe[src*="recaptcha"], iframe[title*="reCAPTCHA"]')};
    }"""

    def __init__(self, browser):
        self.b = browser

    def _on_page(self, fn):
        run = getattr(self.b, "on_page", None)
        return run(fn) if run is not None else self.b._call(fn, retry=False)

    def open(self, url: str) -> None:
        self.b.goto(url)

    def snapshot(self) -> Snap:
        sel = {k: v for k, v in self.FIELDS.items()}
        raw = self._on_page(lambda p: p.evaluate(self.SNAP_JS, sel)) or {}
        return Snap(url=str(raw.get("url") or ""), title=str(raw.get("title") or ""), text=str(raw.get("text") or ""),
                    email=int(raw.get("email") or 0), password=int(raw.get("password") or 0),
                    code=int(raw.get("code") or 0), accounts=list(raw.get("accounts") or []),
                    captcha=int(raw.get("captcha") or 0))

    def fill(self, kind: str, value: str) -> None:
        """Type into the visible field of that kind and submit (Enter, else the Next / Log in button)."""
        css = self.FIELDS[kind]

        def go(p):
            loc = p.locator(css).locator("visible=true").first
            loc.fill(value, timeout=10000)
            loc.press("Enter")
            p.wait_for_timeout(2500)
            try:
                stuck = loc.count() and loc.is_visible() and (loc.input_value() or "") == value   # Enter didn't move on
            except Exception:                                    # the page moved on: the field is gone
                stuck = False
            if stuck:
                for name in ("Next", "Log in", "Log In", "Continue", "Submit", "Verify", "Sign in"):
                    btn = p.get_by_role("button", name=name, exact=True)
                    if btn.count():
                        btn.first.click(timeout=5000)
                        p.wait_for_timeout(2500)
                        break
            return None
        self._on_page(go)

    def choose_account(self, who: str) -> bool:
        def go(p):
            loc = p.locator(f'[data-identifier="{who}"], [data-email="{who}"]').first
            if not loc.count():
                return False
            loc.click(timeout=8000)
            p.wait_for_timeout(2500)
            return True
        return bool(self._on_page(go))

    def click_text(self, label: str) -> bool:
        def go(p):
            for make in (lambda: p.get_by_role("button", name=label), lambda: p.get_by_role("link", name=label),
                         lambda: p.get_by_text(label, exact=False)):
                loc = make()
                if loc.count():
                    loc.first.click(timeout=8000)
                    p.wait_for_timeout(2500)
                    return True
            return False
        return bool(self._on_page(go))

    def screenshot(self, path: str) -> str:
        return self.b.screenshot(path)

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)


def _saved(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _keep(name: str, value: str) -> None:
    try:
        from jarvis.config import set_env_value
        set_env_value(name, value)
    except Exception:
        log.warning("couldn't keep %s", name)


def _user(ctx, site: str, ask: Callable) -> str:
    cfg = SITES[site]
    who = _saved(cfg["user_env"])
    if not who and site == "google":
        addr = str(((getattr(ctx, "config", None) or {}).get("email") or {}).get("address") or "").strip()
        if re.search(r"@(gmail|googlemail)\.com$", addr, re.I):
            who = addr
    if not who:
        who = (ask(f"To sign in to {cfg['name']} I need {cfg['user_ask']}.", CODE_WAIT) or "").strip()
        if who:
            _keep(cfg["user_env"], who)
    return who


def _picture(driver, ctx, site: str, caption: str) -> bool:
    """Send the user a picture of the sign-in page (never while a password is typed in: only on a stop)."""
    try:
        from pathlib import Path

        from jarvis import channels
        from jarvis.config import expand
        folder = expand(((getattr(ctx, "config", None) or {}).get("python") or {}).get("workdir", "~/jarvis-workspace"))
        Path(folder, "screenshots").mkdir(parents=True, exist_ok=True)
        path = str(Path(folder, "screenshots", f"signin-{site}-{time.strftime('%Y%m%d-%H%M%S')}.png"))
        driver.screenshot(path)
        return bool(channels.send_file(path, caption))
    except Exception:
        log.debug("couldn't send a picture of the sign-in page", exc_info=True)
        return False


def first_lines(text: str, n: int = 4) -> str:
    lines = [" ".join(ln.split()) for ln in (text or "").splitlines() if len(ln.split()) >= 2]
    return " / ".join(lines[:n])[:300]


def sign_in(ctx, browser, site: str, driver: Any = None, ask_secret: Callable | None = None,
            tell: Callable | None = None, ask: Callable | None = None) -> Result:
    """Sign in to `site` ('google', 'facebook', 'x') in Tony's browser window. -> Result(ok, what happened/what's left)."""
    from jarvis import channels
    site = site_key(site) or site
    if site not in SITES:
        return Result(False, f"I don't know how to sign in to '{site}' by myself (I can do Google/Blogger, Facebook "
                             "and X)")
    cfg = SITES[site]
    name = cfg["name"]
    d = driver or Driver(browser)
    ask_secret = ask_secret or channels.ask_secret
    tell = tell or channels.tell
    ask = ask or channels.ask_timed
    app = str(getattr(browser, "app_name", "") or "browser")
    steps: list[str] = []
    told_number = ""
    password_tries = 0
    tell(f"🔑 Signing in to {name} in my {app} window myself. I'll tell you if I need anything from you.")
    try:
        d.open(cfg["start"])
        d.wait(2)
        for _ in range(MAX_STEPS):
            s = d.snapshot()
            st = state(site, s)
            log.info("sign-in %s: at step %s", site, st)
            if st == "done":
                return Result(True, f"Signed in to {name} in my {app} window" + (f" ({', '.join(steps)})" if steps
                                                                                   else " (it already was)"), steps)
            if st == "rejected":
                _picture(d, ctx, site, f"{name} refused the sign-in")
                return Result(False, f"{name} refuses to let me sign in from my {app} window (it says: "
                                     f"“{first_lines(s.text, 2)}”). That's {name}'s protection against programs "
                                     f"signing in, and I can't get past it myself: please sign in by hand once in that "
                                     f"{app} window on the laptop (it's then remembered), or say “use Edge”, where "
                                     "you're already signed in.", steps)
            if st == "no_account":
                _keep(cfg["user_env"], "")
                return Result(False, f"{name} says it can't find that account (“{first_lines(s.text, 1)}”). Tell me the "
                                     "right one and I'll try again.", steps)
            if st == "email":
                who = _user(ctx, site, ask_secret)
                if not who:
                    return Result(False, f"I need {cfg['user_ask']} to sign in to {name}; nobody answered.", steps)
                d.fill("email", who)
                steps.append("entered your account")
                continue
            if st == "choose_account":
                who = _user(ctx, site, ask_secret)
                if who and who.lower() in [str(a).lower() for a in s.accounts]:
                    d.choose_account(who)
                    steps.append("picked your account")
                    continue
                if not d.click_text("Use another account"):
                    return Result(False, f"{name} shows a list of accounts and yours isn't on it.", steps)
                continue
            if st in ("password", "wrong_password"):
                if st == "wrong_password" and password_tries:
                    if _saved(cfg["pass_env"]):
                        _keep(cfg["pass_env"], "")
                    tell(f"{name} says that password is wrong.")
                if password_tries >= 2:
                    return Result(False, f"{name} said the password was wrong twice, so I stopped (to avoid locking "
                                         "your account). Check it and ask me again.", steps)
                pw = _saved(cfg["pass_env"]) if not password_tries else ""
                if not pw:
                    pw = ask_secret(f"Your {name} password, please, so I can sign in to {name} in my {app} window "
                                    "(I type it into the page and don't keep it).", CODE_WAIT) or ""
                if not pw:
                    return Result(False, f"I'm at the {name} password step in my {app} window; I need your password "
                                         "to go on (nobody answered).", steps)
                d.fill("password", pw)
                pw = ""
                password_tries += 1
                steps.append("entered your password")
                continue
            if st == "phone":
                number = tap_number(s.text)
                if number and number != told_number:
                    tell(f"📱 {name} wants you to confirm it's you: open the {name} prompt on your phone and tap "
                         f"**{number}**.")
                    told_number = number
                elif not told_number:
                    tell(f"📱 {name} wants you to confirm it's you on your phone: open the notification (or the "
                         f"{name} app) and tap Yes / Approve. The page says: “{first_lines(s.text, 2)}”.")
                    told_number = "-"
                waited = 0.0
                from jarvis.channels import waiting_on_user
                with waiting_on_user():              # waiting for the user's tap: the watchdog doesn't count it
                    while waited < PHONE_WAIT:
                        d.wait(3)
                        waited += 3
                        again = d.snapshot()
                        if state(site, again) != "phone" or tap_number(again.text) != number:
                            break
                    else:
                        waited = -1
                if waited == -1:
                    return Result(False, f"{name} is still waiting for you to approve on your phone"
                                         + (f" (tap {number})" if number and number != "-" else "")
                                         + ". Approve it, then ask me again.", steps)
                steps.append("you approved on your phone")
                continue
            if st == "code":
                where = where_code_went(s.text)
                code = ask_secret(f"{name} wants a verification code" + (f": “{where}”" if where else "")
                                  + ". Send me the code.", CODE_WAIT) or ""
                code = re.sub(r"[\s-]", "", code)
                if not code:
                    return Result(False, f"{name} is asking for a verification code"
                                         + (f" (“{where}”)" if where else "") + "; nobody sent it to me.", steps)
                d.fill("code", code)
                steps.append("entered the code you sent")
                continue
            if st == "unusual":
                who = _user(ctx, site, ask_secret)
                d.fill("code" if s.code else "email", who)
                steps.append("confirmed your username")
                continue
            if st == "choose_way":
                if d.click_text("Tap Yes on your phone or tablet") or d.click_text("Get a verification code"):
                    steps.append("chose the phone check")
                    continue
                _picture(d, ctx, site, f"{name} asks how to verify")
                return Result(False, f"{name} asks how you want to prove it's you (“{first_lines(s.text, 3)}”). I sent "
                                     "you a picture: tell me which option to pick.", steps)
            if st == "skip":
                if any(d.click_text(label) for label in SKIP_LABELS):
                    steps.append("skipped an extra offer")
                    continue
            if st == "captcha":
                _picture(d, ctx, site, f"{name} wants this check")
                got = (ask(f"{name} shows a picture check (I sent it to you). Type the characters you see, or say "
                           "'skip'.", [], CODE_WAIT) or "").strip()
                if not got or got.lower() == "skip":
                    return Result(False, f"{name} wants a picture check (a 'not a robot' test) I can't do myself: "
                                         f"please do it once in my {app} window on the laptop.", steps)
                d.fill("email" if s.email else "code", got)
                steps.append("entered the picture check")
                continue
            _picture(d, ctx, site, f"The {name} sign-in page")
            return Result(False, f"I got stuck on the {name} sign-in page: it says “{first_lines(s.text)}”. I sent you "
                                 "a picture of it.", steps)
        return Result(False, f"The {name} sign-in went on longer than expected ({', '.join(steps) or 'no progress'}); "
                             "I stopped. Ask me again to carry on.", steps)
    except Exception as e:
        log.warning("sign-in to %s failed: %s", site, type(e).__name__)
        return Result(False, f"Signing in to {name} broke off: {str(e)[:160]}", steps)


def past_sign_in(ctx, browser, site: str, reopen: Callable[[], dict]) -> tuple[dict | None, str]:
    """A page asked for a sign-in. If Tony is on Chrome only because Edge failed, he first goes back to Edge (the
    user's sign-ins are there); otherwise, or if that doesn't help, he signs in by himself. Then the page again.
    -> (what the page shows now, "") or (None, what happened / what's left, for the user)."""
    from jarvis import channels
    name = SITES[site]["name"]
    app = lambda: str(getattr(browser, "app_name", "") or "browser")   # noqa: E731 (it can change on the way)
    back = getattr(browser, "back_to_edge", None)
    if back is not None and back(f"your {name} sign-in is in Edge, not in Chrome"):
        try:
            r = reopen()
            if isinstance(r, dict) and not r.get("login") and str(r.get("url") or "").startswith("http"):
                return r, ""
        except Exception as e:
            log.info("back in Edge, the page still didn't open: %s", e)
    if getattr(browser, "on_page", None) is None:            # (a browser that can't run sign-in steps)
        return None, f"you aren't signed in to {name} in my {app()} window"
    if channels.current() is None:                           # a background job: nobody to ask for a password/code
        return None, (f"you aren't signed in to {name} in my {app()} window; ask me on Telegram or the dashboard "
                      "and I'll sign in myself")
    res = sign_in(ctx, browser, site)
    if not res.ok:
        return None, res.message
    try:
        r = reopen()
    except Exception as e:
        return None, f"I signed in to {name}, but the page didn't open afterwards: {str(e)[:120]}"
    if isinstance(r, dict) and r.get("login"):
        return None, f"I signed in to {name}, but the page still asks to sign in in my {app()} window"
    return r, ""
