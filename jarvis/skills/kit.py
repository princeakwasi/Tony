"""Building blocks for the skills Tony writes for himself (create_skill). They are tested and kept stable across
updates, so a self-written skill that uses them keeps working when the rest of Tony changes. Each one fails with a
SkillError that says what went wrong and what fixes it (the model reads it and can tell the user), never with a raw
crash.

    from jarvis.skills import kit
    data = kit.get_json("https://api.example.com/rates", params={"base": "GHS"})
    token = kit.key("EXAMPLE_API_KEY", "the Example rates service")
    seen = kit.load(self, default=[]) ; kit.save(self, seen + [item])
    out = kit.run_tool("fix_problems", action="find")     # another of Tony's tools (same as self.run_tool)
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import urlparse

from .base import Skill, SkillError, report, run_tool  # noqa: F401  (re-exported for self-written skills)

TIMEOUT = 20.0              # seconds: no request waits longer (a service that hangs can't freeze Tony)
AGENT = "Tony/1.0 (personal assistant)"
_sleep = time.sleep         # (tests replace it)
_WHY = {401: "the key or sign-in was refused (wrong, expired or missing)",
        403: "access was refused (the key may lack permission, or the site blocks automated requests)",
        404: "that address or item doesn't exist",
        429: "too many requests: the service's limit is used up for now; try again later"}


def key(name: str, why: str = "") -> str:
    """An API key/token the skill needs, by its setting NAME (e.g. "EXAMPLE_API_KEY"). The first time it's missing,
    the user is asked for it privately (kept out of the chat, the logs and the AI) and it's saved for next time; if
    they can't be asked, the error says how to add it (jarvis secret NAME)."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", name or ""):
        raise SkillError(f"kit.key needs a setting name in capitals, like EXAMPLE_API_KEY (got {name!r})")
    have = (os.environ.get(name) or "").strip()
    if have:
        return have
    purpose = f" for {why}" if why else ""
    try:
        from jarvis import channels
        got = channels.ask_secret(f"I need your {name}{purpose}. Paste it here: it's kept out of our chat and "
                                  "saved for next time.")
    except Exception:
        got = None
    got = (got or "").strip()
    if got:
        try:
            from jarvis.config import set_env_value
            set_env_value(name, got)
        except Exception:
            pass                            # still usable now; just not saved
        os.environ[name] = got
        return got
    raise SkillError(f"this needs {name}{purpose}, which isn't set. The user can add it by running:  "
                     f"jarvis secret {name}   (then ask me again)")


def _host(url: str) -> str:
    return urlparse(url).netloc or url[:60]


def request(method: str, url: str, *, params: dict | None = None, headers: dict | None = None, json_body: Any = None,
            data: Any = None, timeout: float = TIMEOUT, retries: int = 2) -> Any:
    """One HTTP request with a time limit, a few retries when the service is busy or the network blips, and errors
    in plain words. -> the httpx response (status 2xx/3xx only)."""
    import httpx

    if not str(url).startswith(("http://", "https://")):
        raise SkillError(f"not a web address: {url!r}")
    head = {"User-Agent": AGENT, **(headers or {})}
    timeout = min(float(timeout or TIMEOUT), 120.0)
    last = ""
    for attempt in range(max(0, int(retries)) + 1):
        try:
            r = httpx.request(method.upper(), url, params=params, headers=head, json=json_body, data=data,
                              timeout=timeout, follow_redirects=True)
        except httpx.TimeoutException:
            last = f"{_host(url)} didn't answer within {timeout:g} seconds"
        except httpx.HTTPError as e:
            last = f"couldn't reach {_host(url)}: {type(e).__name__}: {str(e)[:160]}"
        else:
            if r.status_code < 400:
                return r
            body = " ".join((r.text or "").split())[:200]
            last = f"{_host(url)} answered {r.status_code}" + (f" ({_WHY[r.status_code]})" if r.status_code in _WHY
                                                               else "") + (f": {body}" if body else "")
            if r.status_code not in (429, 500, 502, 503, 504):
                raise SkillError(last)
            wait = r.headers.get("Retry-After", "")
            if attempt < retries and wait.isdigit() and int(wait) <= 10:
                _sleep(int(wait))
                continue
        if attempt < retries:
            _sleep(1.5 * (attempt + 1))
    raise SkillError(last or f"{_host(url)} didn't work")


def get_json(url: str, *, params: dict | None = None, headers: dict | None = None, timeout: float = TIMEOUT,
             retries: int = 2) -> Any:
    """GET a JSON API -> the decoded data (dict/list)."""
    r = request("GET", url, params=params, headers=headers, timeout=timeout, retries=retries)
    try:
        return r.json()
    except ValueError:
        raise SkillError(f"{_host(url)} didn't send JSON: {' '.join((r.text or '').split())[:160]}") from None


def get_text(url: str, *, params: dict | None = None, headers: dict | None = None, timeout: float = TIMEOUT,
             retries: int = 2) -> str:
    """GET a page or file -> its text."""
    return request("GET", url, params=params, headers=headers, timeout=timeout, retries=retries).text


def post_json(url: str, body: Any = None, *, data: Any = None, params: dict | None = None, headers: dict | None = None,
              timeout: float = TIMEOUT, retries: int = 0) -> Any:
    """POST (JSON `body`, or form `data`) -> the decoded JSON answer, or its text if it isn't JSON. Not retried by
    default: a POST may have done its job before the error."""
    r = request("POST", url, params=params, headers=headers, json_body=body, data=data, timeout=timeout,
                retries=retries)
    try:
        return r.json()
    except ValueError:
        return r.text


def _slot(skill: Skill | str) -> str:
    name = skill if isinstance(skill, str) else getattr(skill, "name", "")
    if not name:
        raise SkillError("kit.load/kit.save need the skill (self) or its name")
    return f"skill:{name}:data"


def _memory(skill: Skill | str, memory=None):
    mem = memory if memory is not None else getattr(getattr(skill, "ctx", None), "memory", None)
    if mem is None:
        raise SkillError("my memory isn't available here, so nothing can be saved")
    return mem


def load(skill: Skill | str, default: Any = None, memory=None) -> Any:
    """The data this skill saved last time (kit.save), or `default`. Kept in Tony's memory database, per skill."""
    raw = _memory(skill, memory).kv_get(_slot(skill), "")
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def save(skill: Skill | str, data: Any, memory=None) -> None:
    """Keep `data` (anything JSON can hold: dict, list, text, numbers) for this skill's next run."""
    try:
        raw = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise SkillError(f"can't save that (only dicts, lists, text and numbers): {e}") from None
    _memory(skill, memory).kv_set(_slot(skill), raw)


def tell(text: str) -> None:
    """Tell the user something right now, while the skill is still working (progress, a number to type...)."""
    try:
        from jarvis import channels
        channels.tell(str(text))
    except Exception:
        pass


def ask(question: str, options: list[str] | None = None) -> str | None:
    """Ask the user a question and wait for the answer (None when nobody can be asked, e.g. a scheduled job)."""
    try:
        from jarvis import channels
        return channels.ask(question, list(options or []))
    except Exception:
        return None
