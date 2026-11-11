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

SCOPES = ["https://www.googleapis.com/auth/blogger", "https://www.googleapis.com/auth/adsense.readonly",
          "https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/calendar.events"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DEFAULT_SECRET = "~/.jarvis/google_client_secret.json"
DEFAULT_TOKEN = "~/.jarvis/google_token.json"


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

    def access_token(self) -> str:
        if not self.token_path.is_file():
            raise GoogleAuthError("not signed in to Google: run `jarvis google-auth` once")
        tok = json.loads(self.token_path.read_text())
        if tok.get("access_token") and tok.get("expires_at", 0) > time.time() + 60:
            return tok["access_token"]
        cid, csec = _client(self.secret_path)
        r = httpx.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                        "client_id": cid, "client_secret": csec}, timeout=20)
        if r.status_code != 200:
            raise GoogleAuthError(f"Google token refresh failed ({r.status_code}): {r.text[:200]}. Run `jarvis google-auth` again.")
        new = r.json()
        tok.update(access_token=new["access_token"], expires_at=time.time() + new.get("expires_in", 3600))
        self._save(tok)
        return tok["access_token"]

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token()}"}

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


def from_config(cfg: dict) -> GoogleAuth:
    g = cfg.get("google", {})
    return GoogleAuth(g.get("client_secret", DEFAULT_SECRET), g.get("token", DEFAULT_TOKEN))
