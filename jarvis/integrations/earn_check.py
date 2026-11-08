"""Live checks for the earning pipeline (Blogger, Facebook Page, X, AdSense), used by `jarvis doctor`.

Each check returns (status, label, detail) where status is OK, FAIL, TODO (not set up yet) or INFO,
and detail says what to do next. Nothing here posts or changes anything: read-only API calls only.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

from jarvis.integrations.google_auth import DEFAULT_SECRET, DEFAULT_TOKEN, GoogleAuth, GoogleAuthError
from jarvis.integrations.social import oauth1_header

Check = tuple[str, str, str]
X_ME_URL = "https://api.x.com/2/users/me"


def _short(r: httpx.Response) -> str:
    return f"{r.status_code}: {r.text[:160]}"


def google_checks(cfg: dict[str, Any], http=httpx) -> tuple[list[Check], dict[str, str] | None]:
    """Client secret, sign-in, blogs (with their IDs) and AdSense. Returns (checks, auth headers or None)."""
    out: list[Check] = []
    g = cfg.get("google", {}) or {}
    secret = Path(g.get("client_secret", DEFAULT_SECRET)).expanduser()
    token = Path(g.get("token", DEFAULT_TOKEN)).expanduser()
    if not secret.is_file():
        out.append(("TODO", "google", f"no Google OAuth client file at {secret} (step: Google Cloud setup)"))
        return out, None
    out.append(("OK", "google", f"client file found ({secret.name})"))
    if not token.is_file():
        out.append(("TODO", "google", "not signed in yet: run  jarvis google-auth"))
        return out, None
    try:
        headers = GoogleAuth(str(secret), str(token)).headers()
    except (GoogleAuthError, KeyError, ValueError) as e:
        out.append(("FAIL", "google", f"sign-in no longer valid ({str(e)[:140]}); run  jarvis google-auth  again"))
        return out, None
    out.append(("OK", "google", "signed in"))
    return out, headers


def blogger_checks(cfg: dict[str, Any], headers: dict[str, str], http=httpx) -> list[Check]:
    out: list[Check] = []
    want = str((cfg.get("blog", {}) or {}).get("blogger_blog_id") or "").strip()
    r = http.get("https://www.googleapis.com/blogger/v3/users/self/blogs", headers=headers, timeout=20)
    if r.status_code != 200:
        hint = " (is 'Blogger API v3' enabled in your Google Cloud project?)" if r.status_code == 403 else ""
        return [("FAIL", "blogger", f"couldn't list your blogs {_short(r)}{hint}")]
    blogs = r.json().get("items", []) or []
    if not blogs:
        return [("TODO", "blogger", "your Google account has no blog yet: create one at blogger.com")]
    for b in blogs:
        out.append(("INFO", "blogger", f"{b.get('name', '?')}  id {b.get('id')}  {b.get('url', '')}"))
    ids = {str(b.get("id")) for b in blogs}
    if not want:
        first = blogs[0].get("id")
        out.append(("TODO", "blogger", f"choose the blog Tony posts to:  jarvis set blog.blogger_blog_id {first}"))
    elif want in ids:
        name = next(b.get("name") for b in blogs if str(b.get("id")) == want)
        out.append(("OK", "blogger", f"Tony will post to '{name}'"))
    else:
        out.append(("FAIL", "blogger", f"blog id {want} isn't one of your blogs; set one of the ids above"))
    return out


def adsense_checks(headers: dict[str, str], http=httpx) -> list[Check]:
    r = http.get("https://adsense.googleapis.com/v2/accounts", headers=headers, timeout=20)
    if r.status_code == 403:
        return [("TODO", "adsense", "enable 'AdSense Management API' in Google Cloud, or no AdSense account yet")]
    if r.status_code != 200:
        return [("FAIL", "adsense", f"couldn't read AdSense {_short(r)}")]
    accts = r.json().get("accounts", []) or []
    if not accts:
        return [("TODO", "adsense", "no AdSense account yet: apply once the blog has ~15-30 good original posts")]
    a = accts[0]
    return [("OK", "adsense", f"account {a.get('name', '?')} ({a.get('state', 'state unknown')})")]


def facebook_checks(cfg: dict[str, Any], http=httpx) -> list[Check]:
    token = os.environ.get("FACEBOOK_PAGE_TOKEN")
    b = cfg.get("blog", {}) or {}
    page_id = str(b.get("facebook_page_id") or "").strip()
    ver = b.get("facebook_api_version", "v21.0")
    if not token:
        return [("TODO", "facebook", "no FACEBOOK_PAGE_TOKEN in ~/.jarvis/env (optional: only for sharing to a Page)")]
    r = http.get(f"https://graph.facebook.com/{ver}/{page_id or 'me'}", params={"fields": "id,name", "access_token": token},
                 timeout=20)
    if r.status_code != 200:
        return [("FAIL", "facebook", f"token rejected {_short(r)} (Page tokens expire; make a long-lived one)")]
    d = r.json()
    if not page_id:
        return [("TODO", "facebook", f"token is for '{d.get('name')}': run  jarvis set blog.facebook_page_id {d.get('id')}")]
    return [("OK", "facebook", f"will share to Page '{d.get('name')}'")]


def x_checks(http=httpx) -> list[Check]:
    keys = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")
    creds = [os.environ.get(k) for k in keys]
    if not any(creds):
        return [("TODO", "x", "no X keys in ~/.jarvis/env (optional: only for posting to X)")]
    if not all(creds):
        missing = [k for k, v in zip(keys, creds) if not v]
        return [("FAIL", "x", f"missing {', '.join(missing)} in ~/.jarvis/env")]
    ck, cs, tk, ts = creds
    r = http.get(X_ME_URL, headers={"Authorization": oauth1_header("GET", X_ME_URL, ck, cs, tk, ts)}, timeout=20)
    if r.status_code != 200:
        return [("FAIL", "x", f"X rejected the keys {_short(r)}")]
    return [("OK", "x", f"will post as @{r.json().get('data', {}).get('username', '?')}")]


def earning_checks(cfg: dict[str, Any], http=httpx) -> list[Check]:
    checks, headers = google_checks(cfg, http)
    if headers:
        checks += blogger_checks(cfg, headers, http)
        checks += adsense_checks(headers, http)
    checks += facebook_checks(cfg, http)
    checks += x_checks(http)
    return checks
