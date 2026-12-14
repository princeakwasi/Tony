"""Google OAuth for Blogger + AdSense, without Google's client libraries.

One-time setup: create a Google Cloud project, enable 'Blogger API v3' and 'AdSense Management API', create an
OAuth client of type 'Desktop app', download its JSON to ~/.jarvis/google_client_secret.json, then run:
    jarvis google-auth
That opens a browser consent page and stores a refresh token in ~/.jarvis/google_token.json (owner-only)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import re
import threading

SCOPES = ["https://www.googleapis.com/auth/blogger", "https://www.googleapis.com/auth/adsense.readonly",
          "https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/calendar.events"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DEFAULT_SECRET = "~/.jarvis/google_client_secret.json"
DEFAULT_TOKEN = "~/.jarvis/google_token.json"
PENDING = "~/.jarvis/google_login_pending.json"   # a sign-in started from chat, waiting for the user (owner-only)
PENDING_MINUTES = 20
RECONNECT = "say 'connect my Google account' and I'll send you a sign-in link"


class GoogleAuthError(RuntimeError):
    pass


def _client(secret_path: Path) -> tuple[str, str]:
    if not secret_path.is_file():
        raise GoogleAuthError(f"Google client secret not found at {secret_path}. See README: 'Blog automation setup'.")
    d = json.loads(secret_path.read_text())
    c = d.get("installed") or d.get("web") or {}
    if not c.get("client_id"):
        raise GoogleAuthError(f"{secret_path} isn't an OAuth client JSON (expected an 'installed' Desktop app client)")
    return c["client_id"], c.get("client_secret", "")


class GoogleAuth:
    def __init__(self, secret_path: str = DEFAULT_SECRET, token_path: str = DEFAULT_TOKEN):
        self.secret_path = Path(secret_path).expanduser()
        self.token_path = Path(token_path).expanduser()

    def _save(self, tok: dict) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps(tok))
        try:
            os.chmod(self.token_path, 0o600)
        except OSError:
            pass

    def access_token(self, force: bool = False) -> str:
        """force=True: get a new one even though the saved one looks fresh (Google refused it: revoked, clock skew)."""
        if not self.token_path.is_file():
            raise GoogleAuthError(f"not signed in to Google yet: {RECONNECT}")
        tok = json.loads(self.token_path.read_text())
        if not force and tok.get("access_token") and tok.get("expires_at", 0) > time.time() + 60:
            return tok["access_token"]
        cid, csec = _client(self.secret_path)
        r = httpx.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                        "client_id": cid, "client_secret": csec}, timeout=20)
        if r.status_code != 200:
            raise GoogleAuthError(self.expired_words(r.status_code, r.text, tok))
        new = r.json()
        tok.update(access_token=new["access_token"], expires_at=time.time() + new.get("expires_in", 3600))
        self._save(tok)
        return tok["access_token"]

    def expired_words(self, status: int, body: str, tok: dict, now: float | None = None) -> str:
        """Why the sign-in stopped, and the fix. Google ends sign-ins after 7 days while the user's Google Cloud app
        is still 'Testing': reconnecting then only lasts another week, so that case gets its one-time fix."""
        age = ((now or time.time()) - float(tok.get("created") or 0)) / 86400 if tok.get("created") else None
        words = (f"my Google sign-in (the one I use for Blogger, Calendar and AdSense; separate from the sign-ins in "
                 f"my Edge window, which are fine) has expired or was removed ({status}: {' '.join(body.split())[:120]})")
        if "invalid_grant" in body and (age is None or 6 <= age <= 8.5):
            pid = self.project_id()
            where = ("https://console.cloud.google.com/apis/credentials/consent" + (f"?project={pid}" if pid else ""))
            seven = ("it ended exactly a week after you signed in, which is what Google does while your Google Cloud "
                     "app is in 'Testing'" if age is not None else "if this keeps happening about once a week, it's "
                     "because your Google Cloud app is still in 'Testing', where Google ends every sign-in after 7 "
                     "days")
            return (f"{words}. {seven[0].upper() + seven[1:]}. One-time fix so it stops: open {where}, click 'Publish "
                    "app' and confirm (status 'In production'; for your own use Google doesn't need to review it), "
                    f"then {RECONNECT}. After that the sign-in keeps working")
        return f"{words}. To fix it, {RECONNECT}"

    def headers(self, force: bool = False) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token(force=force)}"}

    # ---- shared by the terminal sign-in and the sign-in from chat --------------------------------------------------
    def _auth_url(self, cid: str, redirect: str, verifier: str, state: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return AUTH_URL + "?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
            "access_type": "offline", "prompt": "consent", "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state})

    def _exchange(self, code: str, redirect: str, verifier: str, http=None) -> dict:
        cid, csec = _client(self.secret_path)
        r = (http or httpx).post(TOKEN_URL, data={"code": code, "client_id": cid, "client_secret": csec,
                                                  "redirect_uri": redirect, "grant_type": "authorization_code",
                                                  "code_verifier": verifier}, timeout=20)
        if r.status_code != 200:
            raise GoogleAuthError(f"Google didn't accept the sign-in ({r.status_code}): {r.text[:200]}. The code works "
                                  f"once and only for a few minutes: {RECONNECT} again")
        t = r.json()
        if "refresh_token" not in t:
            raise GoogleAuthError("Google returned no refresh token; remove the app at https://myaccount.google.com/"
                                  f"permissions, then {RECONNECT} again")
        tok = {"refresh_token": t["refresh_token"], "access_token": t["access_token"],
               "expires_at": time.time() + t.get("expires_in", 3600), "scope": t.get("scope", ""),
               "created": time.time()}           # when they signed in: a sign-in ending a week later = 'Testing' app
        self._save(tok)
        return tok

    def project_id(self) -> str:
        try:
            d = json.loads(self.secret_path.read_text())
            return (d.get("installed") or d.get("web") or {}).get("project_id", "")
        except (OSError, ValueError):
            return ""

    # ---- sign-in from chat (Telegram, the dashboard): works from a phone ---------------------------------------
    @property
    def pending_path(self) -> Path:
        return self.token_path.parent / Path(PENDING).name

    def pending(self) -> dict:
        try:
            p = json.loads(self.pending_path.read_text())
        except (OSError, ValueError):
            return {}
        return p if time.time() - p.get("created", 0) < PENDING_MINUTES * 60 else {}

    def start_remote_login(self, listen: bool = True) -> str:
        """A sign-in link for the user to open anywhere. -> the link.
        Opened on THIS computer, the page comes back here and the sign-in finishes by itself. Opened on a phone,
        Google sends it to an address only this computer can open (127.0.0.1): the phone shows 'can't be reached',
        and the user sends that address back to Tony, who finishes it with finish_remote_login()."""
        cid, _ = _client(self.secret_path)
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(16)
        srv = None
        if listen:
            try:
                srv = HTTPServer(("127.0.0.1", 0), self._catcher(state))
                port = srv.server_port
            except OSError:
                srv, port = None, 8765
        else:
            port = 8765
        redirect = f"http://127.0.0.1:{port}"
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.pending_path.write_text(json.dumps({"verifier": verifier, "state": state, "redirect": redirect,
                                                 "created": time.time()}))
        try:
            os.chmod(self.pending_path, 0o600)
        except OSError:
            pass
        if srv is not None:
            def serve() -> None:
                srv.timeout = 5
                end = time.time() + PENDING_MINUTES * 60
                while time.time() < end and self.pending().get("state") == state:
                    srv.handle_request()
                srv.server_close()
            threading.Thread(target=serve, daemon=True, name="google-signin").start()
        return self._auth_url(cid, redirect, verifier, state)

    def _catcher(self, state: str):
        auth = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                try:
                    if auth.finish_remote_login("http://127.0.0.1" + self.path):
                        msg = "Signed in. You can close this tab; Tony will confirm in your chat."
                        on_remote_done(msg)
                    else:
                        msg = "Nothing to do here."
                except GoogleAuthError as e:
                    msg = f"Sign-in failed: {e}"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<h2>{msg}</h2>".encode())
        return Handler

    def finish_remote_login(self, text: str, http=None) -> bool:
        """Finish the sign-in from the address Google redirected to (pasted by the user, or caught here).
        -> True when the token is saved. Raises GoogleAuthError with a plain reason otherwise."""
        got = parse_redirect(text)
        if not got:
            return False
        p = self.pending()
        if not p:
            raise GoogleAuthError(f"that sign-in link is too old (they last {PENDING_MINUTES} minutes): {RECONNECT}")
        if got.get("error"):
            self.pending_path.unlink(missing_ok=True)
            raise GoogleAuthError(f"Google said '{got['error']}' (the access wasn't allowed). {RECONNECT} again, and "
                                  "tick every box before pressing Continue")
        if got.get("state") != p["state"]:
            raise GoogleAuthError(f"that address belongs to an older sign-in link: use the newest one, or {RECONNECT}")
        self._exchange(got["code"], p["redirect"], p["verifier"], http=http)
        self.pending_path.unlink(missing_ok=True)
        return True

    def login(self, open_browser=webbrowser.open) -> None:
        """Loopback + PKCE installed-app flow."""
        cid, csec = _client(self.secret_path)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        result: dict[str, str] = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                result.update(q)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                msg = "Signed in. You can close this tab and return to Jarvis." if "code" in q else f"Sign-in failed: {q.get('error')}"
                self.wfile.write(f"<h2>{msg}</h2>".encode())

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        redirect = f"http://127.0.0.1:{srv.server_port}"
        url = AUTH_URL + "?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
            "access_type": "offline", "prompt": "consent", "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state})
        print(f"Opening Google sign-in. If no browser opens, visit:\n{url}\n")
        open_browser(url)
        srv.timeout = 300
        while not result:
            srv.handle_request()
        srv.server_close()
        if result.get("state") != state or "code" not in result:
            raise GoogleAuthError(f"sign-in failed: {result.get('error', 'state mismatch')}")
        r = httpx.post(TOKEN_URL, data={"code": result["code"], "client_id": cid, "client_secret": csec, "redirect_uri": redirect,
                                        "grant_type": "authorization_code", "code_verifier": verifier}, timeout=20)
        if r.status_code != 200:
            raise GoogleAuthError(f"token exchange failed: {r.text[:300]}")
        t = r.json()
        if "refresh_token" not in t:
            raise GoogleAuthError("Google returned no refresh token; remove Jarvis from https://myaccount.google.com/permissions and retry")
        self._save({"refresh_token": t["refresh_token"], "access_token": t["access_token"],
                    "expires_at": time.time() + t.get("expires_in", 3600), "scope": t.get("scope", "")})
        print(f"Saved Google credentials to {self.token_path}")


REDIRECT_RE = re.compile(r"(?:https?://)?(?:127\.0\.0\.1|localhost)(?::\d+)?/?\?\S*\b(?:code|error)=\S+", re.I)


def parse_redirect(text: str) -> dict:
    """The code/state/error from the address Google sent the browser to ('http://127.0.0.1:5123/?state=..&code=..').
    -> {} if the text has no such address."""
    m = REDIRECT_RE.search(text or "")
    if not m:
        return {}
    q = {k: v[0] for k, v in parse_qs(urlparse(m.group(0) if "://" in m.group(0) else "http://" + m.group(0)).query).items()}
    return q if q.get("code") or q.get("error") else {}


def looks_like_redirect(text: str) -> bool:
    return bool(parse_redirect(text))


_listeners: list = []


def on_remote_done(msg: str) -> None:
    """Tell whoever is listening (Runtime -> Telegram/dashboard) that a sign-in opened on this computer finished."""
    for f in list(_listeners):
        try:
            f(msg)
        except Exception:
            pass


def from_config(cfg: dict) -> GoogleAuth:
    g = cfg.get("google", {})
    return GoogleAuth(g.get("client_secret", DEFAULT_SECRET), g.get("token", DEFAULT_TOKEN))
