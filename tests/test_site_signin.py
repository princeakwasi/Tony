"""'Blogger is asking to sign in in my Chrome window': Tony goes back to Edge (where the sign-ins are) when he's on
Chrome only because Edge failed, and otherwise signs in by himself. Passwords and codes are asked privately (Telegram
deletes the message; the dashboard shows a password box) and go only into the page; the number Google shows for the
phone prompt is sent to the user."""
import logging
import threading
import time

import pytest

import jarvis.integrations.browser as br
from jarvis import channels
from jarvis.integrations import site_signin as ss
from jarvis.integrations.site_signin import Snap, past_sign_in, sign_in, state, tap_number
from jarvis.skills import SkillContext
from jarvis.skills.base import SkillError

from test_telegram import ME, FakeAPI, make, msg   # noqa: F401 (make is a fixture)

GOOGLE = "https://accounts.google.com/v3/signin/identifier?continue=https%3A%2F%2Fwww.blogger.com%2F"
EMAIL = Snap(url=GOOGLE, text="Sign in\nUse your Google Account", email=1)
PASSWORD = Snap(url="https://accounts.google.com/v3/signin/challenge/pwd", text="Welcome\nEnter your password", password=1)
WRONG = Snap(url="https://accounts.google.com/v3/signin/challenge/pwd", text="Wrong password. Try again", password=1)
PHONE = Snap(url="https://accounts.google.com/v3/signin/challenge/dp",
             text="2-Step Verification\nCheck your Pixel 7\nGoogle sent a notification to your Pixel 7. Tap Yes on the "
                  "notification, then tap 47 on your phone to verify it's you.")
CODE = Snap(url="https://accounts.google.com/v3/signin/challenge/ipp",
            text="2-Step Verification\nA text message with a 6-digit verification code was just sent to •••• 42", code=1)
REFUSED = Snap(url="https://accounts.google.com/v3/signin/rejected",
               text="Couldn't sign you in\nThis browser or app may not be secure. Learn more")
DONE = Snap(url="https://www.blogger.com/blog/posts/777", text="Posts\nStats")


class FakeDriver:
    def __init__(self, snaps, clickable=()):
        self.snaps, self.clickable = list(snaps), set(clickable)
        self.opened, self.fills, self.clicked = [], [], []

    def open(self, url):
        self.opened.append(url)

    def snapshot(self):
        return self.snaps.pop(0) if len(self.snaps) > 1 else self.snaps[0]

    def fill(self, kind, value):
        self.fills.append((kind, value))

    def choose_account(self, who):
        self.clicked.append(who)
        return True

    def click_text(self, label):
        self.clicked.append(label)
        return label in self.clickable

    def screenshot(self, path):
        return path

    def wait(self, seconds):
        pass


class User:
    """What the user is asked/told, and what they answer."""
    def __init__(self, *answers):
        self.answers, self.asked, self.told = list(answers), [], []

    def ask_secret(self, question, seconds):
        self.asked.append(question)
        return self.answers.pop(0) if self.answers else None

    def tell(self, text):
        self.told.append(text)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    kept, pictures = {}, []
    for name in ("GOOGLE_SIGNIN_EMAIL", "GOOGLE_SIGNIN_PASSWORD", "FACEBOOK_SIGNIN_EMAIL", "FACEBOOK_SIGNIN_PASSWORD",
                 "X_SIGNIN_USERNAME", "X_SIGNIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ss, "_keep", lambda name, value: kept.__setitem__(name, value))
    monkeypatch.setattr(ss, "_picture", lambda d, ctx, site, caption: pictures.append(caption) or True)
    return kept, pictures


def ctx(address="prince@gmail.com"):
    return SkillContext(config={"email": {"address": address}}, memory=None, router=None)


def run(snaps, user, site="google", address="prince@gmail.com", clickable=()):
    d = FakeDriver(snaps, clickable)
    res = sign_in(ctx(address), object(), site, driver=d, ask_secret=user.ask_secret, tell=user.tell,
                  ask=lambda q, opts, s: None)
    return res, d


# ---- where the sign-in is ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("snap, step", [
    (EMAIL, "email"), (PASSWORD, "password"), (WRONG, "wrong_password"), (PHONE, "phone"), (CODE, "code"),
    (REFUSED, "rejected"), (DONE, "done"),
    (Snap(url=GOOGLE, text="Choose an account", accounts=["prince@gmail.com"]), "choose_account"),
    (Snap(url="https://accounts.google.com/v3/signin/x", text="Couldn't find your Google Account"), "no_account"),
    (Snap(url="https://accounts.google.com/speedbump", text="Simplify your sign-in with a passkey\nNot now"), "skip"),
    (Snap(url="https://x.com/home", text="Home"), "done"),
])
def test_each_sign_in_step_is_recognised(snap, step):
    site = "x" if "x.com" in snap.url else "google"
    assert state(site, snap) == step


def test_a_signed_out_landing_page_is_never_taken_for_done():
    assert state("google", Snap(url="https://www.blogger.com/about/", text="Sign in")) != "done"
    assert state("x", Snap(url="https://x.com/", text="Sign in\nCreate account")) != "done"


def test_the_number_to_tap_on_the_phone_is_found():
    assert tap_number(PHONE.text) == "47"
    assert tap_number("Check your phone\n52\nOpen the Gmail app on your Pixel") == "52"
    assert tap_number("Check your phone") == ""


# ---- signing in ----------------------------------------------------------------------------------------------------

def test_google_sign_in_end_to_end_with_the_phone_number_sent_to_the_user(caplog):
    caplog.set_level(logging.DEBUG)
    user = User("s3cret-pw")
    res, d = run([EMAIL, PASSWORD, PHONE, PHONE, DONE], user)
    assert res.ok and "Signed in to Google (Blogger)" in res.message
    assert d.fills == [("email", "prince@gmail.com"), ("password", "s3cret-pw")]   # email from config: not asked
    assert len(user.asked) == 1 and "password" in user.asked[0]
    assert any("**47**" in t for t in user.told)                  # "tap 47 on your phone", straight to the user
    assert user.told[0].startswith("🔑 Signing in")               # the user knows what's going on
    everything = res.message + " ".join(user.told) + " ".join(user.asked) + caplog.text
    assert "s3cret-pw" not in everything                          # the password goes into the page and nowhere else


def test_a_texted_code_is_asked_for_privately_with_where_it_went():
    user = User("123 456")
    res, d = run([CODE, DONE], user)
    assert res.ok and d.fills == [("code", "123456")]
    assert "•••• 42" in user.asked[0]


def test_a_wrong_password_is_said_and_asked_again_then_stops_after_two(quiet):
    user = User("bad1", "bad2", "never")
    res, d = run([PASSWORD, WRONG, WRONG], user)
    assert not res.ok and "wrong twice" in res.message
    assert [k for k, _ in d.fills] == ["password", "password"]    # never a third try (no account lock-out)
    assert sum("password is wrong" in t for t in user.told) == 2


def test_a_wrong_saved_password_is_forgotten(quiet, monkeypatch):
    kept, _ = quiet
    monkeypatch.setenv("GOOGLE_SIGNIN_PASSWORD", "old-saved")
    user = User("new-one")
    res, d = run([PASSWORD, WRONG, DONE], user)
    assert res.ok and d.fills == [("password", "old-saved"), ("password", "new-one")]
    assert kept["GOOGLE_SIGNIN_PASSWORD"] == ""


def test_google_refusing_the_browser_is_explained_with_what_is_left(quiet):
    _, pictures = quiet
    res, _ = run([REFUSED], User())
    assert not res.ok and "may not be secure" in res.message and "use Edge" in res.message
    assert "sign in by hand once" in res.message and pictures


def test_nobody_answering_the_password_says_where_it_stopped():
    res, _ = run([PASSWORD], User())
    assert not res.ok and "password step" in res.message and "need your password" in res.message


def test_the_email_is_asked_once_and_kept_when_config_has_none(quiet):
    kept, _ = quiet
    user = User("me@example.com", "pw")
    res, d = run([EMAIL, PASSWORD, DONE], user, address="")
    assert res.ok and d.fills[0] == ("email", "me@example.com") and kept["GOOGLE_SIGNIN_EMAIL"] == "me@example.com"


def test_offers_after_signing_in_are_skipped_not_answered():
    passkey = Snap(url="https://accounts.google.com/speedbump/passkey", text="Sign in faster with a passkey\nNot now")
    res, d = run([passkey, DONE], User(), clickable=("Not now",))
    assert res.ok and "Not now" in d.clicked and d.fills == []


def test_a_page_it_does_not_know_is_stuck_with_a_picture(quiet):
    _, pictures = quiet
    res, _ = run([Snap(url=GOOGLE, text="Something new and odd here")], User())
    assert not res.ok and "stuck" in res.message and pictures


# ---- getting past a sign-in wall (Blogger page, stats, sharing) ------------------------------------------------------

class Win:
    def __init__(self, back=False, can_sign_in=True, app="Chrome"):
        self.app_name, self._back, self.backs = app, back, []
        if can_sign_in:
            self.on_page = lambda fn, retry=False: None

    def back_to_edge(self, why):
        self.backs.append(why)
        if self._back:
            self.app_name = "Edge"
        return self._back


def test_on_chrome_by_accident_tony_goes_back_to_edge_first(monkeypatch):
    monkeypatch.setattr(ss, "sign_in", lambda *a, **k: pytest.fail("Edge already has the sign-in"))
    page, why = past_sign_in(ctx(), Win(back=True), "google", lambda: {"url": "https://www.blogger.com/stats", "text": "87"})
    assert page["text"] == "87" and why == ""


def test_otherwise_tony_signs_in_himself_then_opens_the_page_again(monkeypatch):
    monkeypatch.setattr(ss, "sign_in", lambda c, b, site: ss.Result(True, "Signed in"))
    channels.use(object())
    try:
        page, why = past_sign_in(ctx(), Win(), "google", lambda: {"url": "https://www.blogger.com/stats", "login": False})
    finally:
        channels.use(None)
    assert page is not None and why == ""


def test_what_is_left_is_passed_on_when_signing_in_fails(monkeypatch):
    monkeypatch.setattr(ss, "sign_in", lambda c, b, site: ss.Result(False, "Google is still waiting for you to approve "
                                                                         "on your phone (tap 47)."))
    channels.use(object())
    try:
        page, why = past_sign_in(ctx(), Win(), "google", lambda: {"login": True})
    finally:
        channels.use(None)
    assert page is None and "tap 47" in why


def test_a_background_job_says_to_ask_on_telegram_instead_of_waiting_for_a_password():
    page, why = past_sign_in(ctx(), Win(), "google", lambda: {"login": True})
    assert page is None and "ask me on Telegram" in why and "Chrome" in why


def test_sharing_signs_in_and_shares_again(monkeypatch):
    from jarvis.skills.blog import _share_after_sign_in

    class Sharer(Win):
        def share(self, net, url, caption, title):
            return {"status": "posted", "app": self.app_name}
    out = _share_after_sign_in(ctx(), Sharer(back=True), "facebook", "https://b.com/p", "cap", "T", {"status": "login"})
    assert out == {"status": "posted", "app": "Edge"}


def test_a_share_that_cannot_sign_in_says_why(monkeypatch):
    from jarvis.skills.blog import _share_after_sign_in

    class Sharer(Win):
        def share(self, *a):
            return {"status": "login"}
    out = _share_after_sign_in(ctx(), Sharer(can_sign_in=False), "x", "https://b.com/p", "c", "T", {"status": "login"})
    assert out["status"] == "login" and "aren't signed in to X in my Chrome window" in out["why"]


# ---- going back to Edge ----------------------------------------------------------------------------------------------

def browser(chrome_auto=True):
    b = br.Browser("/tmp/x", mode="edge", alt={"port": 9223, "profile": "/tmp/c", "exe": ""},
                   home={"port": 9222, "profile": "/tmp/e", "exe": ""}, chrome_auto=chrome_auto)
    b.app, b.port = "chrome", 9223
    return b


def test_back_to_edge_happens_once_per_session(monkeypatch):
    monkeypatch.setattr(br, "find_edge", lambda c="": "msedge.exe")
    b = browser()
    told = []
    b.on_switch = lambda app, why: told.append(app)
    assert b.back_to_edge("sign-in") and (b.app, b.port, b.profile_dir) == ("edge", 9222, "/tmp/e")
    assert told == ["edge"]
    b.app, b.port = "chrome", 9223                                   # Edge broke again: Chrome
    assert not b.back_to_edge("sign-in")                             # no bouncing to and fro


def test_chrome_the_user_chose_is_kept(monkeypatch):
    monkeypatch.setattr(br, "find_edge", lambda c="": "msedge.exe")
    assert not browser(chrome_auto=False).back_to_edge("sign-in")


def test_no_edge_on_the_computer_stays_on_chrome():
    assert not browser().back_to_edge("sign-in")                     # (conftest: find_edge -> None)


def test_older_settings_with_just_app_chrome_count_as_automatic():
    # the laptop's settings from before chrome_auto existed: browser.app=chrome only, saved when Edge failed
    assert br._chrome_auto({"app": "chrome"}) is True
    assert br._chrome_auto({"app": "chrome", "chrome_auto": "false"}) is False
    assert br._chrome_auto({"app": "chrome", "chrome_auto": False}) is False
    assert br._chrome_auto({"app": "chrome", "chrome_auto": True}) is True
    assert br._chrome_auto({"app": "edge"}) is False and br._chrome_auto({}) is False


def test_going_back_to_edge_is_saved_and_told(monkeypatch, tmp_path):
    said = []
    monkeypatch.setattr(br, "announce", said.append)
    c = SkillContext(config={"browser": {"app": "chrome", "chrome_auto": True}}, memory=None, router=None)
    br.switched_to(c, "edge", "your Google (Blogger) sign-in is in Edge, not in Chrome")
    assert c.config["browser"]["app"] == "edge" and c.config["browser"]["chrome_auto"] is False
    assert said and "gone back to Microsoft Edge" in said[0]


# ---- the sign-in skill -----------------------------------------------------------------------------------------------

def test_the_skill_goes_back_to_edge_then_signs_in_and_reports_what_is_left(monkeypatch):
    from jarvis.skills import browser_skills as bs
    win = Win(back=True)
    monkeypatch.setattr(bs, "_browser", lambda c: win)
    monkeypatch.setattr(ss, "sign_in", lambda c, b, site: ss.Result(False, "Google wants a code; nobody sent it"))
    c = SkillContext(config={"browser": {"mode": "edge"}}, memory=None, router=None)
    with pytest.raises(SkillError, match="nobody sent it"):
        bs.SiteSignIn(c).run(site="blogger")
    assert win.backs                                                 # tried Edge (where the sign-ins are) first


def test_the_skill_says_which_sites_it_can_do():
    from jarvis.skills import browser_skills as bs
    with pytest.raises(SkillError, match="Google/Blogger, Facebook and X"):
        bs.SiteSignIn(SkillContext(config={}, memory=None, router=None)).run(site="linkedin")


# ---- asking privately ------------------------------------------------------------------------------------------------

def wait_for(cond, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_telegram_deletes_the_password_message_and_never_hands_it_to_tony(make):
    from jarvis.integrations.telegram import TelegramChannel
    bot, api, llm = make([])
    got = {}
    t = threading.Thread(target=lambda: got.setdefault("v", TelegramChannel(bot, ME).ask_secret("Your password?", 5)))
    t.start()
    assert wait_for(lambda: any(p.secret for p in bot.pending.values()))
    bot.handle_update(msg("hunter2-xyz", uid=7))
    t.join(5)
    assert got["v"] == "hunter2-xyz"
    assert ("deleteMessage", {"chat_id": ME, "message_id": 7}) in api.calls
    assert not any("hunter2" in text for text in api.texts())
    assert llm.calls == [] and bot.jobs.empty()                     # not a new turn: no AI model ever sees it


def test_telegram_refuses_a_password_by_voice_note(make):
    from jarvis.integrations.telegram import TelegramChannel
    bot, api, _ = make([])
    got = {}
    t = threading.Thread(target=lambda: got.setdefault("v", TelegramChannel(bot, ME).ask_secret("Code?", 5)))
    t.start()
    assert wait_for(lambda: any(p.secret for p in bot.pending.values()))
    bot.handle_update({"update_id": 8, "message": {"message_id": 8, "chat": {"id": ME, "type": "private"},
                                                   "from": {"id": ME}, "voice": {"file_id": "v1", "duration": 2}}})
    assert "TYPE it" in api.texts()[-1] and "v" not in got
    bot.handle_update(msg("654321", uid=9))
    t.join(5)
    assert got["v"] == "654321"


def test_the_dashboard_asks_with_a_password_box_and_forgets_the_answer():
    from jarvis.integrations.web import Turn, WebChannel
    turn = Turn("sign in")
    got = {}
    t = threading.Thread(target=lambda: got.setdefault("v", WebChannel(turn).ask_secret("Your password?", 5)))
    t.start()
    assert wait_for(lambda: turn.pending is not None)
    assert turn.pending["secret"] is True
    turn.response = "pw-123"
    turn.event.set()
    t.join(5)
    assert got["v"] == "pw-123" and turn.response is None


def test_a_channel_that_cannot_keep_it_private_is_never_asked():
    class Plain:
        def ask(self, q, o):
            return "would be typed in the open"
    channels.use(Plain())
    try:
        assert channels.ask_secret("Your password?") is None
    finally:
        channels.use(None)
