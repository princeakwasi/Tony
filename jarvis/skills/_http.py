"""Shared HTTP helper for skills. Underscore prefix keeps it out of skill discovery."""
from __future__ import annotations

from typing import Any

import httpx

from .base import SkillError

UA = "JarvisAssistant/0.1 (personal desktop assistant)"


def get_json(url: str, params: dict[str, Any] | None = None, timeout: float = 15) -> Any:
    try:
        r = httpx.get(url, params=params, headers={"User-Agent": UA}, timeout=timeout, follow_redirects=True)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        raise SkillError(f"{url} returned HTTP {e.response.status_code}") from e
    except (httpx.HTTPError, ValueError) as e:
        raise SkillError(f"request to {url} failed: {e}") from e


def get_text(url: str, params: dict[str, Any] | None = None, timeout: float = 15) -> str:
    try:
        r = httpx.get(url, params=params, headers={"User-Agent": UA}, timeout=timeout, follow_redirects=True)
        r.raise_for_status()
        return r.text
    except httpx.HTTPStatusError as e:
        raise SkillError(f"{url} returned HTTP {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise SkillError(f"request to {url} failed: {e}") from e
