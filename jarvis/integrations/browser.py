"""A private, automatable browser for Tony, using Playwright/Chromium in a DEDICATED profile directory that is
separate from the user's real browser — so it starts with no logins and can't touch their main sessions. The user
can sign into sites inside this profile themselves if they want Tony to act there; it persists between runs.

Playwright's sync API is thread-affine, and Tony's turns can run on different threads (terminal, Telegram worker),
so the browser is owned by a single worker thread and every page operation is submitted to it. The page operations
themselves are plain functions of a `page`, so they're unit-tested against a fake page without launching Chromium.
"""
from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

MAX_TEXT = 8000


class BrowserError(RuntimeError):
    pass


# ---- page operations (pure functions of a Playwright page; faked in tests) ----------------

def _readable(page) -> str:
    # innerText of the body is the rendered, visible text (JS already executed)
    try:
        text = page.inner_text("body")
    except Exception:
        text = page.content()
    lines = [ln.strip() for ln in (text or "").splitlines()]
    return "\n".join(ln for ln in lines if ln)


def op_goto(page, url: str) -> dict:
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    return {"url": page.url, "title": page.title(), "text": _readable(page)[:MAX_TEXT]}


def op_read(page) -> dict:
    return {"url": page.url, "title": page.title(), "text": _readable(page)[:MAX_TEXT]}


def _locate(page, target: str):
    """Resolve a target to a locator: a CSS/XPath selector, else visible text/role."""
    t = target.strip()
    if t.startswith(("#", ".", "//", "[")) or ("=" in t and " " not in t):
        return page.locator(t).first
    return page.get_by_text(t, exact=False).first


def op_click(page, target: str) -> dict:
    _locate(page, target).click(timeout=10000)
    page.wait_for_load_state("domcontentloaded", timeout=15000)
    return {"url": page.url, "title": page.title(), "text": _readable(page)[:2000]}


def op_type(page, target: str, text: str, submit: bool = False) -> dict:
    loc = _locate(page, target)
    loc.fill(text, timeout=10000)
    if submit:
        loc.press("Enter")
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    return {"url": page.url, "title": page.title(), "typed_into": target, "submitted": submit}


def op_links(page, limit: int = 40) -> list[dict]:
    out = []
    for el in page.locator("a[href]").all()[:limit]:
        try:
            txt = " ".join((el.inner_text() or "").split())[:80]
            href = el.get_attribute("href") or ""
        except Exception:
            continue
        if txt and href:
            out.append({"text": txt, "href": href})
    return out


def op_screenshot(page, path: str) -> str:
    page.screenshot(path=path, full_page=False)
    return path


# ---- threaded owner of the real browser ----------------------------------------------------

class Browser:
    def __init__(self, profile_dir: str | Path, headless: bool = True, page: Any = None, run: Callable | None = None):
        self.profile_dir = str(Path(profile_dir).expanduser())
        self.headless = headless
        self._page = page                 # tests inject a fake page
        self._direct = run                # tests inject a synchronous runner (bypass the thread/Playwright)
        self._q: "queue.Queue" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._err: Exception | None = None
        self._ctx = None
        self._pw = None
        self.started = False

    # submit a page-op to whichever execution model is in use, block for its result
    def _call(self, fn: Callable[[Any], Any]) -> Any:
        if self._direct is not None:
            return self._direct(lambda: fn(self._page))
        self._ensure()
        box: dict = {"done": threading.Event()}
        self._q.put((fn, box))
        box["done"].wait(60)
        if "error" in box:
            raise BrowserError(str(box["error"]))
        return box.get("result")

    def _ensure(self) -> None:
        if self.started:
            if self._err:
                raise BrowserError(f"browser unavailable: {self._err}")
            return
        self.started = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="browser")
        self._thread.start()
        self._ready.wait(60)
        if self._err:
            raise BrowserError(
                "couldn't start the browser: " + str(self._err)
                + ". Install it with: pip install playwright && playwright install chromium")

    def _loop(self) -> None:
        try:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
            self._ctx = self._pw.chromium.launch_persistent_context(self.profile_dir, headless=self.headless)
            self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        except Exception as e:  # playwright missing, chromium missing, launch failed
            self._err = e
            self._ready.set()
            return
        self._ready.set()
        while True:
            item = self._q.get()
            if item is None:
                break
            fn, box = item
            try:
                box["result"] = fn(self._page)
            except Exception as e:
                box["error"] = e
            finally:
                box["done"].set()
        try:
            self._ctx.close()
            self._pw.stop()
        except Exception:
            pass

    # public API
    def goto(self, url: str) -> dict:
        return self._call(lambda p: op_goto(p, url))

    def read(self) -> dict:
        return self._call(op_read)

    def click(self, target: str) -> dict:
        return self._call(lambda p: op_click(p, target))

    def type(self, target: str, text: str, submit: bool = False) -> dict:
        return self._call(lambda p: op_type(p, target, text, submit))

    def links(self, limit: int = 40) -> list[dict]:
        return self._call(lambda p: op_links(p, limit))

    def screenshot(self, path: str) -> str:
        return self._call(lambda p: op_screenshot(p, path))

    def close(self) -> None:
        if self._direct is not None:
            return
        if self.started and self._thread and self._thread.is_alive():
            self._q.put(None)
            self._thread.join(10)
        self.started = False


def get_browser(ctx) -> Browser:
    """One Browser per session, cached on the shared SkillContext."""
    from jarvis.config import expand

    b = getattr(ctx, "_browser", None)
    if b is None:
        bc = (ctx.config or {}).get("browser", {})
        b = Browser(expand(bc.get("profile_dir", "~/.jarvis/browser-profile")), bool(bc.get("headless", True)))
        ctx._browser = b
    return b
