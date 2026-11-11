"""Posting to a Facebook Page (Graph API) and X (API v2, OAuth 1.0a user context). Stdlib signing, no SDKs."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from urllib.parse import quote

import httpx

X_TWEET_URL = "https://api.x.com/2/tweets"
URL_LEN = 23  # X counts every link as 23 characters


def _pct(s: str) -> str:
    return quote(str(s), safe="~-._")


def oauth1_signature(method: str, url: str, params: dict[str, str], consumer_secret: str, token_secret: str) -> str:
    """RFC 5849 HMAC-SHA1 signature over oauth_* params + query/form params (JSON bodies are not signed)."""
    norm = "&".join(sorted(f"{_pct(k)}={_pct(v)}" for k, v in params.items()))
    base = "&".join([method.upper(), _pct(url), _pct(norm)])
    key = f"{_pct(consumer_secret)}&{_pct(token_secret)}"
    return base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()


def oauth1_header(method: str, url: str, ck: str, cs: str, tk: str, ts: str, extra: dict | None = None,
                  nonce: str | None = None, timestamp: str | None = None) -> str:
    oauth = {"oauth_consumer_key": ck, "oauth_nonce": nonce or secrets.token_hex(16), "oauth_signature_method": "HMAC-SHA1",
             "oauth_timestamp": timestamp or str(int(time.time())), "oauth_token": tk, "oauth_version": "1.0"}
    oauth["oauth_signature"] = oauth1_signature(method, url, {**oauth, **(extra or {})}, cs, ts)
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


class SocialError(RuntimeError):
    pass


def fit_tweet(text: str, link: str = "") -> str:
    budget = 280 - (URL_LEN + 1 if link else 0)
    text = " ".join(text.split())
    if len(text) > budget:
        text = text[: budget - 1].rsplit(" ", 1)[0] + "…"
    return f"{text} {link}".strip()


def post_to_x(text: str, link: str = "") -> str:
    creds = [os.environ.get(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")]
    if not all(creds):
        raise SocialError("X not set up: add X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET to ~/.jarvis/env")
    ck, cs, tk, ts = creds
    body = {"text": fit_tweet(text, link)}
    r = httpx.post(X_TWEET_URL, json=body, timeout=20,
                   headers={"Authorization": oauth1_header("POST", X_TWEET_URL, ck, cs, tk, ts)})
    if r.status_code not in (200, 201):
        raise SocialError(f"X rejected the post ({r.status_code}): {r.text[:300]}")
    tid = r.json()["data"]["id"]
    return f"https://x.com/i/web/status/{tid}"


def post_to_facebook_page(message: str, link: str, page_id: str, api_version: str = "v27.0") -> str:
    token = os.environ.get("FACEBOOK_PAGE_TOKEN")
    if not token or not page_id:
        raise SocialError("Facebook not set up: add FACEBOOK_PAGE_TOKEN to ~/.jarvis/env, then `jarvis doctor` shows the "
                          "`jarvis set blog.facebook_page_id ...` command to run")
    r = httpx.post(f"https://graph.facebook.com/{api_version}/{page_id}/feed",
                   data={"message": message, "link": link, "access_token": token}, timeout=20)
    if r.status_code != 200:
        raise SocialError(f"Facebook rejected the post ({r.status_code}): {r.text[:300]}")
    pid = r.json().get("id", "")
    return f"https://www.facebook.com/{pid}" if pid else "posted"


def facebook_share_link(url: str) -> str:
    """Facebook's own share page for a link: opened while signed in, the user just clicks Post (their own profile)."""
    return "https://www.facebook.com/sharer/sharer.php?u=" + quote(url, safe="")


def share_to_own_profile(teaser: str, url: str, open_browser: bool = True) -> str:
    """Apps can't post to a personal Facebook profile (Meta removed that in 2018). Instead: copy the teaser, open
    Facebook's share page for the link in the user's own browser, and let them click Post."""
    link = facebook_share_link(url)
    copied = False
    try:
        import pyperclip
        pyperclip.copy(f"{teaser} {url}".strip())
        copied = True
    except Exception:
        pass
    opened = False
    if open_browser:
        try:
            import webbrowser
            opened = webbrowser.open(link)
        except Exception:
            pass
    return (("opened Facebook's share page in your browser" if opened else f"share it here: {link}")
            + (" (the teaser is copied: paste it as the caption)" if copied else "") + ". Click Post to share it on your profile.")
