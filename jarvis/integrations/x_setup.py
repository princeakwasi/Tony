"""`jarvis x-setup`: paste the four X (Twitter) keys, check them against X, and save them only if they work.

X's developer portal gives an app two pairs of keys: the app's own "API Key and Secret" (consumer keys) and,
for your account, an "Access Token and Secret". Posting needs the app's permissions set to Read and write
BEFORE the access token is generated; a token made while the app was read-only stays read-only.
"""
from __future__ import annotations

from typing import Callable

import httpx

from jarvis.integrations.social import oauth1_header

X_ME_URL = "https://api.x.com/2/users/me"
KEYS = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")


def check(ck: str, cs: str, tk: str, ts: str, http=httpx) -> tuple[bool, str, str]:
    """-> (ok, @username or error, access level reported by X, '' if it didn't say)."""
    r = http.get(X_ME_URL, headers={"Authorization": oauth1_header("GET", X_ME_URL, ck, cs, tk, ts)}, timeout=20)
    level = (r.headers.get("x-access-level") or "").lower()
    if r.status_code != 200:
        try:
            j = r.json()
            msg = j.get("detail") or j.get("title") or (j.get("errors") or [{}])[0].get("message") or r.text[:200]
        except ValueError:
            msg = r.text[:200]
        return False, f"X said {r.status_code}: {msg}", level
    return True, "@" + str(r.json().get("data", {}).get("username", "?")), level


def run(ask_secret: Callable[[str], str], say: Callable[[str], None], http=httpx) -> int:
    from jarvis.config import set_env_value

    say("Paste the four keys from developer.x.com > your app > Keys and tokens (each hidden as you paste).")
    labels = ("API Key (consumer key): ", "API Key Secret: ", "Access Token: ", "Access Token Secret: ")
    vals = [ask_secret(lbl).strip() for lbl in labels]
    if not all(vals):
        say("All four are needed. Nothing was saved.")
        return 1
    try:
        ok, who, level = check(*vals, http=http)
    except httpx.HTTPError as e:
        say(f"Couldn't reach X ({e}). Nothing was saved.")
        return 1
    if not ok:
        say(f"Failed: {who}. Nothing was saved.")
        say("Check that you copied each key into the right box and that the keys belong to the same app. "
            "If you regenerated any key, the old one stopped working.")
        return 1
    for name, v in zip(KEYS, vals):
        path = set_env_value(name, v)
    say(f"Saved. Tony will post to X as {who}. The keys are in {path}.")
    if level and "write" not in level:
        say("WARNING: these keys are READ-ONLY, so posting will fail. In the app's 'User authentication settings' set "
            "App permissions to 'Read and write', then REGENERATE the Access Token and Secret and run this again.")
    else:
        say("Posting also needs the app set to 'Read and write' before the Access Token was made. "
            "If the first share says 403/'not permitted', regenerate the Access Token and Secret and run this again.")
    say("Check with:  jarvis doctor   (Earning pipeline -> x)")
    return 0
