"""`jarvis facebook-setup`: turn a short-lived token from Meta's Graph API Explorer into a Page token that doesn't
expire, and save it. Needs the Meta app's App ID and App Secret (they stay on this computer).

Flow: short-lived user token -> long-lived user token (fb_exchange_token) -> /me/accounts -> the Page's token.
A Page token obtained from a long-lived user token has no expiry.
"""
from __future__ import annotations

from typing import Any, Callable

import httpx


class FacebookSetupError(RuntimeError):
    pass


def _err(r: httpx.Response) -> str:
    try:
        return r.json().get("error", {}).get("message") or r.text[:200]
    except ValueError:
        return r.text[:200]


def long_lived_user_token(app_id: str, app_secret: str, short_token: str, ver: str = "v27.0", http=httpx) -> str:
    r = http.get(f"https://graph.facebook.com/{ver}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": app_secret,
        "fb_exchange_token": short_token}, timeout=20)
    if r.status_code != 200:
        msg = _err(r)
        hint = ("the App Secret doesn't match this app: copy it again from App settings > Basic (click Show)"
                if "secret" in msg.lower() or "client" in msg.lower() else
                "the token has probably expired: click Generate Access Token again, copy the new one, and rerun this"
                if "expired" in msg.lower() or "session" in msg.lower() or "oauth" in msg.lower() else
                "check the App Secret, and that the token came from this same app")
        raise FacebookSetupError(f"Facebook refused the token exchange: {msg} ({hint})")
    return r.json()["access_token"]


def app_of_token(token: str, ver: str = "v27.0", http=httpx) -> dict | None:
    """Which Meta app a token was made for: {"id", "name"}, or None if Facebook won't say."""
    try:
        r = http.get(f"https://graph.facebook.com/{ver}/app", params={"access_token": token, "fields": "id,name"}, timeout=20)
        d = r.json() if r.status_code == 200 else {}
    except Exception:
        return None
    return {"id": str(d["id"]), "name": d.get("name", "")} if d.get("id") else None


def pages(user_token: str, ver: str = "v27.0", http=httpx) -> list[dict[str, Any]]:
    r = http.get(f"https://graph.facebook.com/{ver}/me/accounts",
                 params={"access_token": user_token, "fields": "id,name,access_token,tasks"}, timeout=20)
    if r.status_code != 200:
        raise FacebookSetupError(f"couldn't list your Pages: {_err(r)}")
    return [p for p in r.json().get("data", []) if p.get("access_token")]


def run(ask: Callable[[str], str], ask_secret: Callable[[str], str], say: Callable[[str], None],
        ver: str = "v27.0", http=httpx) -> int:
    from jarvis.config import set_env_value, set_user_setting

    import re

    say("Paste from developers.facebook.com (nothing is sent anywhere except to Facebook).")
    app_id = re.sub(r"\s+", "", ask("App ID (just press Enter to work it out from the token): "))
    app_secret = ask_secret("App Secret (hidden as you paste): ").strip()
    short = ask_secret("User access token from Graph API Explorer (hidden): ").strip()
    if not (app_secret and short):
        say("The App Secret and the token are both needed. Nothing was saved.")
        return 1
    owner = app_of_token(short, ver, http)
    if owner and owner["id"] != app_id:
        if app_id:
            say(f"Note: the App ID you typed ({app_id[:20]}) isn't the app this token belongs to. Using the token's app: "
                f"'{owner['name']}' (App ID {owner['id']}).")
        app_id = owner["id"]
    if not app_id:
        say("Couldn't work out the App ID from the token. Type it in: My Apps > your app > App settings > Basic "
            "(a long number). Nothing was saved.")
        return 1
    if not app_id.isdigit():
        say(f"'{app_id[:20]}' isn't an App ID: an App ID is only digits, on My Apps > your app > App settings > Basic "
            "(not the App Secret, not a Page ID). Nothing was saved.")
        return 1
    try:
        long_token = long_lived_user_token(app_id, app_secret, short, ver, http)
        found = pages(long_token, ver, http)
    except FacebookSetupError as e:
        say(f"Failed: {e}")
        return 1
    if not found:
        say("No Pages found. Make sure the token has pages_show_list and pages_manage_posts, and that you chose your "
            "Page when Facebook asked which Pages to allow.")
        return 1
    if len(found) == 1:
        page = found[0]
        if ask(f"Share to the Page '{page['name']}'? (y/n): ").strip().lower() not in ("y", "yes"):
            say("Not linked. Nothing was saved.")
            return 1
    else:
        for i, p in enumerate(found, 1):
            say(f"  {i}. {p['name']}")
        choice = ask("Which Page should Tony share to? Number: ").strip()
        if not choice.isdigit() or not 1 <= int(choice) <= len(found):
            say("No valid choice. Nothing was saved.")
            return 1
        page = found[int(choice) - 1]
    if "CREATE_CONTENT" not in (page.get("tasks") or ["CREATE_CONTENT"]):
        say(f"Warning: your role on '{page['name']}' may not allow posting (tasks: {page.get('tasks')}).")
    env = set_env_value("FACEBOOK_PAGE_TOKEN", page["access_token"])
    set_user_setting("blog.facebook_page_id", str(page["id"]))
    set_user_setting("blog.facebook_share", "page")
    say(f"Saved. Tony will share to the Page '{page['name']}'. The Page token is in {env} and doesn't expire.")
    say("Check with:  jarvis doctor   (Earning pipeline -> facebook)")
    return 0


def disconnect(say: Callable[[str], None] = print) -> int:
    """`jarvis facebook-setup off`: forget the Page and go back to sharing on your own profile."""
    from jarvis.config import remove_env_value, set_user_setting
    had = remove_env_value("FACEBOOK_PAGE_TOKEN")
    set_user_setting("blog.facebook_page_id", "")
    set_user_setting("blog.facebook_share", "personal")
    say(("Disconnected the Facebook Page (its token is deleted). " if had else "No Page was linked. ")
        + "When you publish, Tony now opens Facebook's share page so you can post it on your own profile.")
    return 0
