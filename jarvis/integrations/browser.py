"""A private, automatable browser for Tony, using Playwright/Chromium in a DEDICATED profile directory that is
separate from the user's real browser — so it starts with no logins and can't touch their main sessions. The user
can sign into sites inside this profile themselves if they want Tony to act there; it persists between runs.

Playwright's sync API is thread-affine, and Tony's turns can run on different threads (terminal, Telegram worker),
so the browser is owned by a single worker thread and every page operation is submitted to it. The page operations
themselves are plain functions of a `page`, so they're unit-tested against a fake page without launching Chromium.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

MAX_TEXT = 8000


EDITOR_URL = __import__("re").compile(r"/(post|page)/(edit|create|new)\b", __import__("re").I)   # Blogger editors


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


NUMBER_JS = r"""(() => {
  document.querySelectorAll('[data-tony-id]').forEach(e => e.removeAttribute('data-tony-id'));
  const out = []; let n = 0;
  const sel = 'a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=link],[role=tab],[role=menuitem],[role=menuitemradio],[role=option],[role=combobox],[role=listbox],[aria-haspopup],[onclick]';
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none' || el.disabled) continue;
    if (++n > 80) break;
    el.setAttribute('data-tony-id', String(n));
    const tag = el.tagName;
    const kind = tag === 'A' ? 'link' : tag === 'SELECT' ? 'dropdown'
      : (tag === 'INPUT' || tag === 'TEXTAREA') ? ('box' + (el.type && !['text', 'textarea'].includes(el.type) ? ' ' + el.type : ''))
      : ((el.getAttribute('aria-haspopup') || 'false') !== 'false' || ['combobox', 'listbox'].includes(el.getAttribute('role'))) ? 'menu'
      : ['option', 'menuitemradio'].includes(el.getAttribute('role')) ? 'option' : 'button';   // 'menu' opens a list of choices
    const label = (el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') || el.title || el.name || el.alt || '')
      .trim().replace(/\s+/g, ' ').slice(0, 70);
    out.push([n, kind, label, tag === 'A' ? (el.getAttribute('href') || '').slice(0, 90) : '']);
  }
  return out;
})()"""


def op_elements(page) -> list[list]:
    """Number every visible link, button and box on the page (they're clicked/typed into by that number)."""
    try:
        return page.evaluate(NUMBER_JS) or []
    except Exception:
        return []


STRUCTURE_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  // each piece of text separately, so <span>17</span><b>07:00</b> reads "17 07:00", not "1707:00"
  const words = el => { const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), parts = [];
    while (w.nextNode()) { const t = clean(w.currentNode.textContent); const pe = w.currentNode.parentElement;
      if (t && pe && getComputedStyle(pe).display !== 'none' && !['SCRIPT', 'STYLE'].includes(pe.tagName)) parts.push(t); }
    return parts.join(' '); };
  const out = { tables: [], dated: [], login: !!document.querySelector('input[type=password]') };
  const taken = new Set();
  // tables and grids: every row as "Header: cell | Header: cell", so a day stays paired with its shift
  for (const t of document.querySelectorAll('table, [role=grid], [role=table]')) {
    if (!vis(t) || out.tables.length >= 6) continue;
    const rows = [...t.querySelectorAll('tr, [role=row]')];
    if (rows.length < 2) continue;
    const cellsOf = r => [...r.querySelectorAll('th, td, [role=columnheader], [role=gridcell], [role=cell], [role=rowheader]')];
    const head = cellsOf(rows[0]).map(c => words(c) || clean(c.getAttribute('aria-label')));
    const lines = [];
    for (const r of rows.slice(1, 120)) {
      const cells = cellsOf(r).map(c => words(c) || clean(c.getAttribute('aria-label') || c.title));
      if (!cells.some(Boolean)) continue;
      lines.push(cells.map((c, i) => (head[i] && head.length === cells.length ? head[i] + ': ' : '') + (c || '-')).join(' | '));
    }
    if (lines.length) taken.add(t);
    if (lines.length) out.tables.push((head.filter(Boolean).length ? 'Columns: ' + head.join(' | ') + '\n' : '') + lines.join('\n'));
  }
  // calendar cells/events: the date often lives only in an attribute, not in the visible text
  const sel = '[data-date],[datetime],[data-day],[aria-label],[title]';
  const datey = /\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\d{1,4}[\/.-]\d{1,2}[\/.-]\d{1,4}|\d{1,2}:\d{2}/i;
  const seen = new Set();
  for (const el of document.querySelectorAll(sel)) {
    if (out.dated.length >= 150 || !vis(el)) continue;
    const box = el.closest('table, [role=grid], [role=table]');
    if (box && taken.has(box)) continue;   // already listed row by row
    const attr = clean(el.getAttribute('data-date') || el.getAttribute('datetime') || el.getAttribute('data-day')
                       || el.getAttribute('aria-label') || el.title);
    if (!attr || !datey.test(attr)) continue;
    const text = words(el).slice(0, 120);
    const line = text && !attr.includes(text) ? attr + ' => ' + text : attr;
    if (seen.has(line)) continue;
    seen.add(line); out.dated.push(line.slice(0, 200));
  }
  return out;
})()"""


def op_structure(page) -> dict:
    """Tables row-by-row with their headers, and date-labelled calendar cells (dates kept from attributes)."""
    try:
        return page.evaluate(STRUCTURE_JS) or {}
    except Exception:
        return {}


def structured_text(st: dict, chars: int = 5000) -> str:
    parts = [f"Table {i}:\n{t}" for i, t in enumerate(st.get("tables") or [], 1)]
    if st.get("dated"):
        parts.append("Dated items (calendar cells/events, date as the page labels it):\n" + "\n".join(st["dated"]))
    return "\n\n".join(parts)[:chars]


BUSY_JS = r"""(() => {
  const vis = el => { const r = el.getBoundingClientRect(), st = getComputedStyle(el);
                      return r.width > 1 && r.height > 1 && st.visibility !== 'hidden' && st.display !== 'none'; };
  for (const el of document.querySelectorAll('[aria-busy=true],[role=progressbar],.spinner,.loading,.loader,.skeleton'))
    if (vis(el)) return true;
  return /^(loading|please wait|fetching)\b/im.test(document.body ? document.body.innerText : '');
})()"""


def settle(page, idle_ms: int = 6000, stable_ms: int = 8000) -> None:
    """Wait for a script-built page (schedules, dashboards, calendars) to finish loading: network quiet, no visible
    "Loading…"/spinner, and the text unchanged for ~1.5 s. Never raises: a page that never settles is read as it
    is once `stable_ms` runs out."""
    try:
        page.wait_for_load_state("networkidle", timeout=idle_ms)
    except Exception:
        pass
    try:
        last, same, waited = None, 0, 0
        while waited < stable_ms:
            now = page.inner_text("body") or ""
            try:
                busy = bool(page.evaluate(BUSY_JS))
            except Exception:
                busy = False
            same = same + 1 if (now == last and now.strip() and not busy) else 0
            if same >= 3:
                return
            last = now
            page.wait_for_timeout(500)
            waited += 500
    except Exception:
        pass


DISMISS_JS = r"""(() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    return r.width > 10 && r.height > 10 && st.visibility !== 'hidden' && st.display !== 'none' && +st.opacity !== 0; };
  const cands = new Set(document.querySelectorAll('[role=dialog],[role=alertdialog],[aria-modal=true],dialog[open],' +
    '.modal.show,.modal.in,.modal.open,.modal.is-active,.popup,.lightbox'));
  const area = innerWidth * innerHeight;
  let seen = 0;
  for (const el of document.body ? document.body.querySelectorAll('div,section,aside') : []) {
    if (++seen > 4000) break;
    const st = getComputedStyle(el);
    if (st.position === 'fixed' && (+st.zIndex || 0) >= 10) {
      const r = el.getBoundingClientRect();
      if (r.width * r.height > area * 0.12) cands.add(el);
    }
  }
  const CLOSE = /^(×|✕|✖|╳|x|close|close dialog|schließen|schliessen|got it|ok,? got it|verstanden|alles klar|später|spaeter|not now|no,? thanks|nein,? danke|skip|überspringen|dismiss|later|maybe later|fermer|cerrar)$/i;
  const DANGER = /delete|löschen|remove|entfernen|confirm|bestätig|submit|absend|senden|send|buy|kauf|pay|bezahl|accept|akzept|agree|zustimm|sign|unterschreib|cancel shift|tausch|swap|apply|bewerb|book|buch/i;
  const label = b => clean(b.innerText || b.getAttribute('aria-label') || b.title || b.value);
  const all = [...cands].filter(d => d.isConnected && vis(d));
  const out = { closed: [], open: [] };
  for (const d of all) {
    if (all.some(o => o !== d && o.contains(d))) continue;   // the outermost pop-up only
    const text = clean(d.innerText).slice(0, 160);
    if (!text) continue;
    const hasForm = d.querySelector('input:not([type=hidden]):not([type=checkbox]),textarea,select');
    const btns = [...d.querySelectorAll('button,[role=button],a,[aria-label],[class*=close],[class*=Close]')].filter(vis);
    let target = null;
    if (d.getAttribute('role') !== 'alertdialog') {
      target = btns.find(b => CLOSE.test(label(b))
        || (/close|dismiss/i.test(String(b.className) + ' ' + (b.getAttribute('aria-label') || '')) && label(b).length <= 20));
      const plain = btns.filter(b => b.tagName === 'BUTTON' || b.getAttribute('role') === 'button');
      if (!target && !hasForm && plain.length === 1) target = plain[0];
      if (target && DANGER.test(label(target))) target = null;
    }
    if (target) { target.click(); out.closed.push(text); } else out.open.push(text);
  }
  return out;
})()"""


def dismiss_popups(page) -> dict:
    """Close welcome/notice pop-ups that cover the page (Escape, a close/×/'Got it' button, or the only button of a
    pop-up with no form). Never clicks anything that confirms, deletes, accepts or pays, and never closes a warning
    (alertdialog). Returns {"closed": [their text], "open": [pop-ups still showing]}."""
    out = {"closed": [], "open": []}
    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    for _ in range(2):
        try:
            r = page.evaluate(DISMISS_JS) or {}
        except Exception:
            break
        out["closed"] += r.get("closed") or []
        out["open"] = r.get("open") or []
        if not r.get("closed"):
            break
        try:
            page.wait_for_timeout(500)
        except Exception:
            pass
    return out


def _page(page, chars: int = MAX_TEXT, popups: dict | None = None) -> dict:
    st = op_structure(page)
    return {"url": page.url, "title": page.title(), "text": _readable(page)[:chars], "elements": op_elements(page),
            "structured": structured_text(st), "login": bool(st.get("login")), "popups": popups or {}}


def op_goto(page, url: str) -> dict:
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    settle(page)
    return _page(page, popups=_clear(page))


def _clear(page) -> dict:
    pops = dismiss_popups(page)
    if pops["closed"]:
        settle(page, idle_ms=2000, stable_ms=3000)   # what was behind it may load only now
    return pops


def op_read(page) -> dict:
    settle(page, idle_ms=3000, stable_ms=4000)
    return _page(page, popups=_clear(page))


def op_back(page) -> dict:
    page.go_back(wait_until="domcontentloaded", timeout=20000)
    settle(page)
    return _page(page)


def op_scroll(page, direction: str = "down") -> dict:
    page.mouse.wheel(0, -900 if direction == "up" else 900)
    page.wait_for_timeout(600)
    return _page(page, 4000)


def _numbered(t: str) -> str | None:
    import re
    m = re.fullmatch(r"\s*(?:#|no\.?\s*|number\s*|\[)?(\d{1,3})\]?\s*", t)
    return m.group(1) if m else None


def _locate(page, target: str):
    """A target is the element's number (from the page listing), a CSS/XPath selector, or its visible text."""
    t = target.strip()
    num = _numbered(t)
    if num:
        return page.locator(f'[data-tony-id="{num}"]').first
    if t.startswith(("#", ".", "//", "[")) or ("=" in t and " " not in t):
        return page.locator(t).first
    return page.get_by_text(t, exact=False).first


def op_click(page, target: str) -> dict:
    _locate(page, target).click(timeout=10000)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    settle(page)
    return _page(page, 3000)


def _locate_field(page, target: str):
    """A text box: by selector, else its label, placeholder (grey hint text), or accessible name."""
    t = target.strip()
    num = _numbered(t)
    if num:
        return page.locator(f'[data-tony-id="{num}"]').first
    if t.startswith(("#", ".", "//", "[")) or ("=" in t and " " not in t):
        return page.locator(t).first
    for make in (lambda: page.get_by_label(t, exact=False), lambda: page.get_by_placeholder(t, exact=False),
                 lambda: page.get_by_role("textbox", name=t), lambda: page.get_by_role("searchbox", name=t)):
        try:
            loc = make()
            if loc.count():
                return loc.first
        except Exception:
            continue
    return page.get_by_text(t, exact=False).first


def op_type(page, target: str, text: str, submit: bool = False) -> dict:
    loc = _locate_field(page, target)
    loc.fill(text, timeout=10000)
    if submit:
        loc.press("Enter")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        settle(page)
        return {**_page(page, 3000), "typed_into": target, "submitted": True}
    return {"url": page.url, "title": page.title(), "typed_into": target, "submitted": False}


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


def op_tabs(ctx) -> list[dict]:
    out = []
    for i, p in enumerate(ctx.pages, 1):
        try:
            out.append({"n": i, "title": p.title() or "(untitled)", "url": p.url})
        except Exception:
            continue
    return out


SITE_WORDS = {   # what people call a site -> words found in its address
    "gmail": "mail.google", "email": "mail", "mail": "mail", "youtube": "youtube", "facebook": "facebook",
    "fb": "facebook", "whatsapp": "web.whatsapp", "instagram": "instagram", "twitter": "x.com", "x": "x.com",
    "blogger": "blogger", "blog": "blogger", "drive": "drive.google", "docs": "docs.google", "sheets": "docs.google",
    "calendar": "calendar.google", "maps": "google.com/maps", "linkedin": "linkedin", "chatgpt": "chatgpt",
    "claude": "claude.ai", "github": "github", "outlook": "outlook", "portal": "portal", "moodle": "moodle",
    "canvas": "canvas", "classroom": "classroom.google", "netflix": "netflix", "spotify": "spotify",
    "tiktok": "tiktok", "telegram": "web.telegram", "amazon": "amazon", "jumia": "jumia", "adsense": "adsense"}
TAB_STOP = {"tab", "tabs", "the", "my", "a", "an", "to", "go", "switch", "open", "find", "page", "one", "that", "this",
            "on", "in", "with", "where", "of", "please", "sir", "browser", "window", "chrome", "edge", "site", "website",
            "show", "me", "and", "it", "is", "has", "use", "work", "operate", "select", "click"}
ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5,
            "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}


def tab_score(which: str, title: str, url: str = "") -> int:
    """How well a tab fits what the user called it ('my gmail tab', 'the blogger one', 'the cedi article'). 0 = no."""
    words = [w for w in re.findall(r"[a-z0-9.+#-]+", (which or "").lower()) if w not in TAB_STOP and len(w) >= 2]
    t, u = (title or "").lower(), (url or "").lower()
    host = re.sub(r"^https?://(www\.)?", "", u).split("/")[0]
    s = 0
    for w in words:
        site = SITE_WORDS.get(w)
        if site and site in u:
            s += 5
        if re.search(rf"\b{re.escape(w)}", t):
            s += 3
        if w in host:
            s += 3
        elif len(w) >= 4 and w in u:
            s += 1
    return s


def ordinal_tab(which: str, count: int) -> int | None:
    """'3', 'tab 3', 'the second tab', 'the last one' -> index, else None."""
    w = str(which).strip().lower()
    m = re.fullmatch(r"(?:tab\s*)?#?(\d{1,3})(?:st|nd|rd|th)?(?:\s*tab)?", w)
    if m and 1 <= int(m.group(1)) <= count:
        return int(m.group(1)) - 1
    if re.search(r"\blast\b", w) and count:
        return count - 1
    for word, n in ORDINALS.items():
        if re.search(rf"\b{word}\b", w) and n <= count:
            return n - 1
    return None


def find_tab(tabs: list[dict], which: str) -> int:
    """'3' / 'the second tab' / 'my gmail tab' / words from its title or address -> index into ctx.pages"""
    i = ordinal_tab(which, len(tabs))
    if i is not None:
        return i
    scored = [(tab_score(which, t["title"], t["url"]), -k, k) for k, t in enumerate(tabs)]
    best = max(scored, default=(0, 0, 0))
    if best[0] > 0:
        return best[2]
    raise BrowserError(f"no tab matches '{which}'. Open tabs: " + "; ".join(f"{t['n']}. {t['title']}" for t in tabs))


def op_screenshot(page, path: str) -> str:
    page.screenshot(path=path, full_page=False)
    return path


def op_snapshots(page, max_parts: int = 3) -> list[bytes]:
    """The whole page as pictures, top to bottom, each about one screen tall, so a vision model can read a long
    schedule without it being shrunk into a blur."""
    settle(page, idle_ms=3000, stable_ms=4000)
    _clear(page)
    data = page.screenshot(full_page=True)
    try:
        import io

        from PIL import Image
        img = Image.open(io.BytesIO(data))
        w, h = img.size
        step = max(900, min(h, int(w * 0.9)))
        parts = []
        for top in range(0, h, step):
            if len(parts) >= max_parts:
                break
            buf = io.BytesIO()
            img.crop((0, top, w, min(h, top + step))).save(buf, format="PNG")
            parts.append(buf.getvalue())
        return parts or [data]
    except Exception:
        return [data]


# ---- playing music/video in a visible browser --------------------------------------------------

VIDEO_STATE_JS = """() => { const v = document.querySelector('video'); if (!v) return null;
  return {paused: v.paused, ended: v.ended, t: v.currentTime, ready: v.readyState, muted: v.muted}; }"""
REJECT_JS = r"""(() => {
  const want = /^(reject all|alle ablehnen|tout refuser|rechazar todo|rifiuta tutto|alles afwijzen|odrzuć wszystko)$/i;
  for (const b of document.querySelectorAll('button, [role=button], input[type=submit]')) {
    const t = (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    if (want.test(t)) { b.click(); return true; }
  }
  return false;
})()"""


def _reject_cookie_screen(page) -> None:
    """YouTube's 'Before you continue' screen (EU): always choose 'Reject all' (never accept anything)."""
    try:
        if page.evaluate(REJECT_JS):
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            page.wait_for_timeout(1500)
    except Exception:
        pass


def _state(page) -> dict | None:
    try:
        return page.evaluate(VIDEO_STATE_JS)
    except Exception:
        return None


def op_play_video(page, url: str) -> dict:
    """Open a YouTube video (or a search-results page, then its first video) and make sure it's really playing:
    the video isn't paused and its time moves. -> {"playing", "title", "url", "why"}"""
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    _reject_cookie_screen(page)
    if "/results" in page.url:
        try:
            page.wait_for_selector("ytd-video-renderer a#video-title, a#video-title", timeout=15000)
            page.locator("ytd-video-renderer a#video-title, a#video-title").first.click(timeout=10000)
            page.wait_for_url("**/watch**", timeout=15000)
        except Exception as e:
            return {"playing": False, "title": page.title(), "url": page.url, "why": f"couldn't open a result ({e})"[:200]}
    try:
        page.wait_for_selector("video", timeout=15000)
    except Exception:
        return {"playing": False, "title": page.title(), "url": page.url, "why": "no video on the page"}
    page.wait_for_timeout(1500)
    playing = False
    for attempt in range(4):
        st = _state(page)
        if st and not st["paused"] and not st["ended"]:
            t0 = st["t"]
            page.wait_for_timeout(1500)
            st2 = _state(page)
            if st2 and not st2["paused"] and st2["t"] > t0:
                playing = True
                break
            continue
        try:     # nudge it: big play button, then play(), then a real click on the player (counts as the user's tap)
            if attempt == 0:
                page.locator(".ytp-large-play-button").first.click(timeout=3000)
            elif attempt == 1:
                page.evaluate("() => { const v = document.querySelector('video'); if (v) v.play(); }")
            else:
                page.locator("video").first.click(timeout=3000)
        except Exception:
            pass
        page.wait_for_timeout(1500)
    if playing:
        try:
            page.evaluate("() => { const v = document.querySelector('video'); if (v) { v.muted = false; "
                          "if (v.volume < 0.2) v.volume = 0.6; } }")
        except Exception:
            pass
    title = (page.title() or "").removesuffix(" - YouTube").strip()
    return {"playing": playing, "title": title, "url": page.url, "why": "" if playing else "it stayed paused"}


# ---- downloading what a page offers ---------------------------------------------------------------------------

FILE_EXT = re.compile(r"\.(mp3|m4a|aac|wav|flac|ogg|opus|wma|zip|pdf|epub|jpg|jpeg|png)$", re.I)
DOWNLOADY = re.compile(r"download|herunterladen|t[eé]l[eé]charger|descargar|baixar|scarica|\bmp3\b|\bget (the )?(song|track|file)\b", re.I)
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma")
SAFE_OTHER_EXT = (".txt", ".csv", ".epub", ".docx", ".xlsx", ".pptx", ".mp4", ".mkv", ".srt")


def sniff(head: bytes) -> str:
    """What a file really is, from its first bytes (a 'download' button can hand out an ad page or a program)."""
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio"
    if head[4:8] == b"ftyp" or head[:4] in (b"fLaC", b"OggS", b"0&\xb2u") or (head[:4] == b"RIFF" and head[8:12] == b"WAVE"):
        return "audio"
    if head[:4] == b"%PDF":
        return "pdf"
    if head[:4] == b"PK\x03\x04":
        return "zip"
    if head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image"
    if head[:2] == b"MZ" or head[:4] in (b"\x7fELF", b"\xcf\xfa\xed\xfe") or head[:2] == b"#!":
        return "program"
    if head.lstrip()[:20].lower().startswith((b"<!doctype", b"<html", b"<?xml", b"<head", b"<script")):
        return "page"
    return "other"


def _place(tmp: Path, name: str, audio_dir: Path, other_dir: Path, max_bytes: int, source: str) -> dict:
    import shutil

    from jarvis.skills.download import safe_name, unique
    size = tmp.stat().st_size
    with open(tmp, "rb") as f:
        kind = sniff(f.read(32))
    name = safe_name(name or "download")
    ext = Path(name).suffix.lower()
    if size > max_bytes:
        raise BrowserError(f"the file is {size / 2**20:.0f} MB, over the {max_bytes // 2**20} MB limit; not saved")
    if kind in ("program", "page") or (kind == "other" and ext not in SAFE_OTHER_EXT):
        what = {"program": "a PROGRAM", "page": "a web page"}.get(kind, "an unknown kind of file")
        raise BrowserError(f"that button gave {what}, not the song/file (usually an ad or a fake download button), "
                           "so I deleted it. Look for the site's real download link.")
    if kind == "audio" and ext not in AUDIO_EXT + (".mp4",):
        with open(tmp, "rb") as f:
            head = f.read(12)
        name += ".m4a" if head[4:8] == b"ftyp" else ".mp3"
        ext = Path(name).suffix.lower()
    folder = audio_dir if (kind == "audio" and ext in AUDIO_EXT) else other_dir
    folder.mkdir(parents=True, exist_ok=True)
    dest = unique(folder / name)
    shutil.move(str(tmp), dest)
    return {"path": str(dest), "kind": kind, "size": size, "from": source}


def op_download(page, target: str, audio_dir: Path, other_dir: Path, max_bytes: int = 60 * 2**20,
                wait_s: float = 45, downloads_dir: Path | None = None) -> dict:
    import shutil
    import tempfile
    tmp_dir = Path(tempfile.mkdtemp(prefix="tony-dl-"))
    try:
        return _download(page, target, audio_dir, other_dir, max_bytes, wait_s, downloads_dir, tmp_dir)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)    # a refused file never stays behind


def _download(page, target: str, audio_dir: Path, other_dir: Path, max_bytes: int,
              wait_s: float, downloads_dir: Path | None, tmp_dir: Path) -> dict:
    """Click/follow a download link or button (by number, text or selector) and save what it gives: songs to
    audio_dir, other files to other_dir. Programs and web pages are refused. Pop-ups opened by the click are closed."""
    from urllib.parse import unquote, urljoin, urlparse
    loc = _locate(page, target)
    href, label = None, ""
    try:
        href = loc.get_attribute("href", timeout=3000)
    except Exception:
        pass
    try:
        label = " ".join([loc.inner_text(timeout=2000) or "", loc.get_attribute("aria-label", timeout=1000) or "",
                          loc.get_attribute("title", timeout=1000) or ""])
    except Exception:
        pass
    url = urljoin(page.url, href) if href else ""
    if not (DOWNLOADY.search(f"{label} {href or ''}") or FILE_EXT.search(urlparse(url).path or "")):
        raise BrowserError(f"'{(label.strip() or target)[:60]}' doesn't look like a download link or button. Open the "
                           "song's own page and use its Download button (by number).")
    tmp = tmp_dir / "file"
    if url and FILE_EXT.search(urlparse(url).path):          # a direct file link: fetch it with the page's cookies
        resp = page.context.request.get(url, timeout=int(wait_s * 1000))
        if not resp.ok:
            raise BrowserError(f"the site answered {resp.status} for that file")
        tmp.write_bytes(resp.body())
        return _place(tmp, unquote(Path(urlparse(url).path).name), audio_dir, other_dir, max_bytes, page.url)
    ctx = page.context
    before = list(ctx.pages)
    got: list = []

    def on_download(d):
        got.append(d)

    def watch(p):
        p.on("download", on_download)
    page.on("download", on_download)
    ctx.on("page", watch)
    dl_dir = downloads_dir or (Path.home() / "Downloads")
    try:
        existing = {f.name for f in dl_dir.iterdir()} if dl_dir.is_dir() else set()
    except OSError:
        existing = set()
    found_file = None
    try:
        loc.click(timeout=10000)
        waited = 0.0
        while waited < wait_s and not got:
            page.wait_for_timeout(500)
            waited += 0.5
            if waited >= 6 and dl_dir.is_dir():           # Edge (remote-controlled) may save straight to Downloads
                new = [f for f in dl_dir.iterdir() if f.name not in existing and f.is_file()
                       and not f.name.endswith((".crdownload", ".tmp", ".part", ".partial"))]
                if new:
                    found_file = max(new, key=lambda f: f.stat().st_mtime)
                    break
    finally:
        for obj, ev, fn in ((ctx, "page", watch), (page, "download", on_download)):
            try:
                obj.remove_listener(ev, fn)
            except Exception:
                pass
        for p in list(ctx.pages):                         # close ad pop-ups the click opened
            if p not in before and p is not page:
                try:
                    p.close()
                except Exception:
                    pass
    if got:
        d = got[0]
        d.save_as(str(tmp))
        return _place(tmp, d.suggested_filename, audio_dir, other_dir, max_bytes, page.url)
    if found_file is not None:
        import shutil
        shutil.move(str(found_file), tmp)
        return _place(tmp, found_file.name, audio_dir, other_dir, max_bytes, page.url)
    raise BrowserError("clicking it didn't start a download (the site may show a countdown or another page first). "
                       "Read the page again and pick the next Download button.")


# ---- sharing a link from the user's own accounts (like a post's share buttons) ----------------------------------

FB_POST = re.compile(r"^(post|share|share now|post to facebook|share to feed|teilen|jetzt teilen|posten|publier|partager"
                     r"|compartir|publicar)$", re.I)
LOGIN_URL = re.compile(r"/login|/i/flow/login|/checkpoint|/signin|accounts\.google", re.I)


def _needs_login(page) -> bool:
    try:
        if LOGIN_URL.search(page.url):
            return True
        return bool(page.evaluate("!!document.querySelector('input[type=password]')"))
    except Exception:
        return False


def _moved_on(page, share_page: str, pressed) -> bool:
    """After pressing Post: did the share page finish? It closed itself, went to another page (X goes to your home
    timeline, which has a Post button of its own, so 'is there a Post button?' can't tell), or the very button we
    pressed is gone."""
    try:
        if page.is_closed():
            return True
        if re.search(r"sharer|/intent/|share_dialog|dialog/share|/compose/", share_page) and \
                not re.search(r"sharer|/intent/|share_dialog|dialog/share|/compose/", page.url or ""):
            return True
    except Exception:
        return True
    if pressed is not None:
        try:
            return not pressed.is_visible()          # detached or hidden: the composer closed
        except Exception:
            return True
    return False


def _words(s: str) -> str:
    """Lower-case words only, apostrophes dropped ('Ghana’s' and 'Ghana's' both -> 'ghanas')."""
    s = re.sub(r"[’‘'`´]", "", (s or "").lower())
    return " ".join(re.findall(r"\w+", s))


def verify_marks(url: str, title: str = "", text: str = "") -> list[str]:
    """What a shared post would show on the user's own feed: the start of its title or caption (not just the blog's
    name, which older posts share)."""
    marks = []
    for s in (title, text):
        words = _words(s).split()
        if len(words) >= 4:
            marks.append(" ".join(words[:6]))
    slug = re.sub(r"\.html?$", "", (url or "").rstrip("/").rsplit("/", 1)[-1]).lower()
    if len(slug) > 12:
        marks.append(slug)
    return marks


def op_verify_shared(page, network: str, marks: list[str]) -> bool:
    """Look at the user's own Facebook profile / X profile for the post. -> True if it's there."""
    if not marks:
        return False
    try:
        if network == "facebook":
            page.goto("https://www.facebook.com/me", wait_until="commit", timeout=60000)
        else:
            page.goto("https://x.com/home", wait_until="commit", timeout=60000)
            handle = None
            for _ in range(20):
                handle = page.evaluate("document.querySelector('a[data-testid=\"AppTabBar_Profile_Link\"]')"
                                       "?.getAttribute('href')")
                if handle:
                    break
                page.wait_for_timeout(1000)
            if not handle:
                return False
            page.goto("https://x.com" + handle, wait_until="commit", timeout=60000)
        for _ in range(35):                      # the newest posts appear as the page fills in (X is slow)
            page.wait_for_timeout(1000)
            try:
                body = _words(page.inner_text("body"))          # words only, like the marks
            except Exception:
                continue
            if any(_words(m) in body for m in marks):
                return True
    except Exception:
        return False
    return False


FB_POST_JS = r"""() => {
  const want = /^(post|share|share now|post to facebook|share to feed|teilen|jetzt teilen|posten|publier|partager|compartir|publicar)$/i;
  const els = Array.from(document.querySelectorAll('[role=button],button,[data-testid],a[role=link],div[aria-label]'));
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    if (el.closest('[aria-hidden="true"]')) continue;                  // behind a pop-up
    if (/\/compose\//.test(el.getAttribute('href') || '')) continue;    // X's side-menu "Post": opens a new, empty box
    const name = (el.getAttribute('aria-label') || el.innerText || el.textContent || '').trim();
    const tid = el.getAttribute('data-testid') || '';
    if (want.test(name) || /tweetButton/i.test(tid)) { el.click(); return name || tid || 'post'; }
  }
  return '';
}"""


def _press_post(page, button, js: str = FB_POST_JS) -> tuple[bool, str]:
    """Press the Post/Share button. -> (clicked?, detail). Tries the located button, then a live JS click by visible
    text (catches a stale/re-rendered or unnamed div[role=button] that the role locator misses)."""
    try:
        button.first.click(timeout=8000)
        return True, ""
    except Exception as e:
        err = str(e).splitlines()[0][:120]
    try:
        hit = page.evaluate(js)
        if hit:
            return True, ""
    except Exception:
        pass
    return False, err


X_SIGNED_OUT_JS = r"""() => !!document.querySelector('[data-testid="loginButton"],[data-testid="signupButton"],' +
  '[data-testid="login"],a[href="/login"],a[href^="/i/flow/login"],a[href^="/i/flow/signup"]')"""
X_SIGNED_IN_JS = r"""() => !!document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"],' +
  '[data-testid="AppTabBar_Profile_Link"]')"""
X_POST_BUTTON_JS = r"""() => Array.from(document.querySelectorAll('[data-testid],[role=button],button')).some(el => {
  const r = el.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false;
  const tid = el.getAttribute('data-testid') || '';
  const name = (el.getAttribute('aria-label') || el.innerText || '').trim();
  return /tweetButton/i.test(tid) || /^(post|tweet|post all)$/i.test(name);
})"""
X_SIGNED_OUT_WORDS = re.compile(r"sign in to x|log in to x|don.t miss what.s happening|people on x are the first to know|"
                                r"join x today|sign up now|create account\s+already have an account", re.I)
X_LOCKED = re.compile(r"your account (is|has been) (locked|suspended|temporarily (locked|restricted))|account suspended|"
                      r"verify (you'?re|you are) (a )?human|arkose|unusual activity|confirm (it'?s|that it'?s) you|"
                      r"we.ve temporarily limited|complete the (puzzle|challenge)", re.I)
X_ERROR = re.compile(r"something went wrong|try reloading|rate limit|over the daily limit|you are over|"
                     r"this page (is down|doesn.t exist)|hmm\.\.\.this page|can.t be reached|temporarily unavailable", re.I)


def _js(page, script: str) -> bool:
    try:
        return bool(page.evaluate(script))
    except Exception:
        return False


def _x_signed_out(page) -> bool:
    """X's signed-out page: its address stays /intent/post and there is no password box (that comes a click later),
    only 'Log in' / 'Sign up' buttons, so _needs_login alone misses it."""
    if _js(page, X_SIGNED_OUT_JS):
        return True
    if _js(page, X_SIGNED_IN_JS):           # your own account menu is there: words like "Sign up now" are in a post
        return False
    try:
        return bool(X_SIGNED_OUT_WORDS.search(page.inner_text("body")[:3000]))
    except Exception:
        return False


def _x_post_button(page) -> bool:
    """A Post button by its look (X renames data-testids now and then), not only the one we know."""
    return _js(page, X_POST_BUTTON_JS)


# X's share link now opens its compose pop-up OVER your home timeline. The timeline's own "What's happening?" box (empty,
# so its Post button is greyed out) and the side menu's "Post" link come before the pop-up in the page, so "the first
# Post button" is the wrong one: pressing it did nothing, every time. These find the Post button of the box that holds
# THIS post, and read only the pop-up and X's notices afterwards (never other people's posts on the timeline).
X_OURS = '[data-tony-post="1"]'
X_OUR_POST_JS = r"""(arg) => {
  const words = s => ((s || '').toLowerCase().replace(/[’‘'`´]/g, '').match(/[\p{L}\p{N}_]+/gu) || []).join(' ');
  const want = (arg.want || []).filter(w => w && w.length > 8);
  const seen = el => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const ready = el => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
  const isPost = el => {
    if (el.closest('a')) return false;                     // the side menu's "Post" is a link to a new, empty box
    const tid = el.getAttribute('data-testid') || '';
    const name = (el.getAttribute('aria-label') || el.innerText || '').trim();
    return /^tweetButton(Inline)?$/i.test(tid) || /^(post|tweet|post all)$/i.test(name);
  };
  const posts = root => Array.from(root.querySelectorAll('[data-testid],[role=button],button')).filter(b => isPost(b) && seen(b));
  const mark = el => {
    document.querySelectorAll('[data-tony-post]').forEach(e => e.removeAttribute('data-tony-post'));
    el.setAttribute('data-tony-post', '1');
    return true;
  };
  for (const box of document.querySelectorAll('[data-testid^="tweetTextarea_"],[role="textbox"][contenteditable="true"]')) {
    const has = words(box.innerText);
    if (!want.some(w => has.includes(w))) continue;
    for (let el = box.parentElement; el; el = el.parentElement) {   // the nearest Post button up from our box
      const hit = posts(el)[0];
      if (hit) return mark(hit);
    }
  }
  if (!arg.loose) return false;
  for (const d of document.querySelectorAll('[role="dialog"]')) {   // our words not drawn in yet: the pop-up's button
    const hit = posts(d)[0];
    if (hit) return mark(hit);
  }
  const hit = posts(document).find(b => ready(b) && !b.closest('[aria-hidden="true"]'));
  return hit ? mark(hit) : false;
}"""
X_CLICK_OURS_JS = r"""() => { const b = document.querySelector('[data-tony-post="1"]'); if (!b) return ''; b.click();
  return 'Post'; }"""
X_NOTICES_JS = r"""() => {
  const strip = el => {                                    // the post's own words aren't X's answer
    let t = el.innerText || '';
    el.querySelectorAll('[role="textbox"],[contenteditable="true"]').forEach(b => {
      const s = (b.innerText || '').trim(); if (s) t = t.split(s).join(' '); });
    return t;
  };
  if (!document.querySelector('[data-testid="primaryColumn"],[data-testid="cellInnerDiv"]')) return strip(document.body);
  return Array.from(document.querySelectorAll('[role="dialog"],[data-testid="toast"],[role="alert"]')).map(strip).join('\n');
}"""


def _x_our_post_button(page, url: str, text: str, seconds: int = 20):
    """The Post button of the box holding this post (marked, so a second click finds it again). -> locator or None."""
    want = [w for w in (_words(url), " ".join(_words(text).split()[:5])) if len(w) > 8]
    for i in range(seconds):
        try:
            if page.evaluate(X_OUR_POST_JS, {"want": want, "loose": i >= 6}):
                return page.locator(X_OURS)
        except Exception:
            pass
        try:
            page.wait_for_timeout(1000)
        except Exception:
            pass
    return None


def _x_notices(page) -> str | None:
    """What X says after Post: the pop-up and its notices only (on a page of its own: the page). None if unreadable."""
    try:
        t = page.evaluate(X_NOTICES_JS)
    except Exception:
        return None
    return t[:4000] if isinstance(t, str) else None


def _page_words(page, n: int = 160) -> str:
    try:
        return " ".join((page.inner_text("body") or "").split())[:n]
    except Exception:
        return ""


def _x_trouble(page) -> dict | None:
    """What X shows instead of a Post button: signed out, a locked account / security check, or one of its error
    pages (reloaded once). -> a share result, or None if it's none of those."""
    if _x_signed_out(page) or _needs_login(page):
        return {"network": "x", "status": "login", "detail": page.url}
    for attempt in range(2):
        try:
            body = page.inner_text("body")[:4000]
        except Exception:
            body = ""
        m = X_LOCKED.search(body)
        if m:
            return {"network": "x", "status": "blocked",
                    "detail": f"X asked for a security check or locked the account (“{_snippet(body, m)}”)"}
        m = X_ERROR.search(body)
        if not m:
            return None
        if attempt == 0:                           # X's "Something went wrong. Try reloading.": reload once
            try:
                page.reload(wait_until="commit", timeout=60000)
                page.wait_for_timeout(8000)
                if _x_post_button(page):
                    return None
            except Exception:
                pass
            continue
        return {"network": "x", "status": "failed", "detail": f"X said: “{_snippet(body, m)}”"}
    return None


def _x_compose(page, text: str, url: str) -> bool:
    """X's share page won't show its Post button: write the post in X's own compose box instead. -> typed it?"""
    try:
        page.goto("https://x.com/compose/post", wait_until="commit", timeout=60000)
    except Exception:
        return False
    in_popup = page.locator('[role="dialog"] [data-testid="tweetTextarea_0"], '
                            '[role="dialog"] div[role="textbox"][contenteditable="true"]')
    anywhere = page.locator('[data-testid="tweetTextarea_0"], div[role="textbox"][contenteditable="true"]')
    for i in range(30):
        try:                                   # the pop-up's box, not the timeline's "What's happening?" behind it
            box = in_popup if in_popup.count() or i < 6 else anywhere
            if box.count():
                box.first.click(timeout=5000)
                page.keyboard.type(f"{text} {url}".strip(), delay=5)
                return True
        except Exception:
            pass
        if _x_signed_out(page) or _needs_login(page):
            return False
        page.wait_for_timeout(1000)
    return False


def op_share(page, network: str, url: str, text: str) -> dict:
    """Share `url` with `text` on the user's own Facebook or X through the site's share page (exactly what a blog
    post's share buttons open), signed in as the user. -> {"network", "status": posted|login|failed, "detail"}"""
    from urllib.parse import urlencode
    if network == "facebook":
        share_url = "https://www.facebook.com/sharer/sharer.php?" + urlencode({"u": url})
    else:
        share_url = "https://x.com/intent/post?" + urlencode({"text": text, "url": url})
    button = (page.get_by_role("button", name=FB_POST) if network == "facebook"
              else page.locator('[data-testid="tweetButton"], [data-testid="tweetButtonInline"]'))
    ready = (lambda: _x_signed_out(page) or _x_post_button(page)) if network == "x" else None
    if not _open_patiently(page, share_url, button, ready=ready):
        if network != "x":
            return {"network": network, "status": "failed",
                    "detail": "the share page didn't finish loading (slow or busy connection)"}
        trouble = _x_trouble(page)                 # X opened but showed no Post button: find out what it shows
        if trouble is not None or button.count() or _x_post_button(page):
            pass                                   # a reload brought the Post button back: carry on
        elif not _x_compose(page, text, url):      # else write it in X's own compose box and press Post there
            trouble = {"network": "x", "status": "failed",
                       "detail": "X's share page opened but showed no Post button, and neither did X's compose box"
                                 + (f" (it showed: “{_page_words(page)}”)" if _page_words(page) else " (the page "
                                    "stayed blank: X may be down or blocked on this connection)")}
        if trouble is not None:
            shot = _evidence(page, "x")
            if shot:
                trouble["screenshot"] = shot
            return trouble
    if _needs_login(page) or (network == "x" and _x_signed_out(page)):
        return {"network": network, "status": "login", "detail": page.url}
    if network == "facebook":
        try:   # the caption box ("Say something about this...") is optional: the link is shared either way
            box = page.locator('[contenteditable="true"][role="textbox"], textarea').first
            if text and box.count():
                box.click(timeout=5000)
                page.keyboard.type(text, delay=5)
        except Exception:
            pass
    js = FB_POST_JS
    if network == "x":                         # the Post button of THIS post's box, not the timeline's behind it
        ours = _x_our_post_button(page, url, text)
        if ours is not None:
            button, js = ours, X_CLICK_OURS_JS
    _wait_enabled(page, button)                # a click before the page is ready does nothing on X
    try:
        pressed = button.first.element_handle(timeout=5000)
    except Exception:
        pressed = None
    share_page = page.url                      # before pressing: X may already be on your timeline when we look
    clicked, click_err = _press_post(page, button, js)
    if not clicked:                            # something may be covering it (a cookie/consent overlay): clear and retry
        try:
            dismiss_popups(page)
        except Exception:
            pass
        clicked, click_err = _press_post(page, button, js)
    if not clicked:
        return {"network": network, "status": "failed",
                "detail": f"couldn't find or press the Post button ({click_err})"[:200]}
    clicked_again = False
    for i in range(50):                       # up to ~25 s for the site to take it
        if _moved_on(page, share_page, pressed):
            return {"network": network, "status": "posted", "detail": ""}
        body = _x_notices(page) if network == "x" else None
        if body is None:
            try:
                body = page.inner_text("body")[:4000]
            except Exception:
                body = ""
        low = body.lower()
        if re.search(r"already said that|already posted this|duplicate", low):
            return {"network": network, "status": "posted", "detail": "it was already posted (the site said so)"}
        if re.search(r"your post was sent|post shared|shared to your feed|\bposted\b", low):
            return {"network": network, "status": "posted", "detail": ""}
        rejected = re.search(r"against our community standards|content (couldn.t|can.t|could not) be shared|link (is|has "
                             r"been) blocked|blocked (this|the) link|looks like spam|can.t share this link|we removed "
                             r"your post|this link (isn.t|is not) allowed|link (goes|went) against", low)
        if rejected:
            return {"network": network, "status": "rejected",
                    "detail": f"{NETWORK_NAMES_BR.get(network, network)} refused the link: “{_snippet(body, rejected)}”"}
        check = re.search(r"verify (you'?re|you are) (a )?human|are you a robot|unusual (login )?activity|confirm (it'?s|"
                          r"that it'?s) you|confirm your identity|security check|arkose|captcha|authenticate|"
                          r"suspicious|/checkpoint", low + " " + (page.url or "").lower())
        if check:
            return {"network": network, "status": "blocked",
                    "detail": f"{NETWORK_NAMES_BR.get(network, network)} asked for a security check "
                              f"(“{_snippet(body, check)}”)"}
        robot = re.search(r"might be automated|looks automated", low)       # X turning posts away as a bot's
        if robot:
            return {"network": network, "status": "failed",
                    "detail": f"{NETWORK_NAMES_BR.get(network, network)} turned it away as automated, for now: "
                              f"“{_snippet(body, robot)}”"}
        err = re.search(r"something went wrong|try again|couldn.t (post|send)|we limit how often|temporarily blocked|"
                        r"can.t use this feature|limit|not allowed|restricted|suspended", low)
        if err:
            return {"network": network, "status": "failed", "detail": f"the site said: “{_snippet(body, err)}”"}
        if i == 12 and not clicked_again:     # ~6 s and still sitting there, button ready: the click didn't land
            clicked_again = True
            try:
                if pressed is not None and pressed.is_visible() and pressed.is_enabled():
                    pressed.click(timeout=5000)
            except Exception:
                pass
        page.wait_for_timeout(500)
    return {"network": network, "status": "unconfirmed", "detail": "pressed Post but the site didn't show a confirmation"}


NETWORK_NAMES_BR = {"facebook": "Facebook", "x": "X"}


def _snippet(body: str, m) -> str:
    """The site's own words around a match (one line, short)."""
    start = max(0, m.start() - 60)
    return " ".join(body[start:m.end() + 80].split())[:160]


def _evidence(page, network: str) -> str:
    """A picture of what the site showed after Post was pressed (so the user sees why). -> path or ''"""
    import tempfile
    import time as _t
    path = Path(tempfile.gettempdir()) / f"tony-share-{network}-{_t.strftime('%Y%m%d-%H%M%S')}.png"
    try:
        page.screenshot(path=str(path))
        return str(path)
    except Exception:
        return ""


def _wait_enabled(page, button, seconds: float = 15) -> None:
    """Until the Post button can really be pressed (X shows it greyed out while the page wakes up), then a moment."""
    for _ in range(int(seconds * 2)):
        try:
            b = button.first
            if b.is_enabled() and (b.get_attribute("aria-disabled") or "false") != "true":
                break
        except Exception:
            pass
        page.wait_for_timeout(500)
    try:
        page.wait_for_timeout(1200)
    except Exception:
        pass


def _open_patiently(page, url: str, button, start_s: float = 60, ready_s: float = 45, tries: int = 2,
                    ready: Callable[[], bool] | None = None) -> bool:
    """Open a heavy page (Facebook's share page on a slow line) without giving up at the first slow request: wait only
    for it to START loading, then until its Post button or a sign-in form shows (or `ready()` says it's usable, e.g.
    X's signed-out page). -> True when it's usable."""
    host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
    for _ in range(max(1, tries)):
        try:
            page.goto(url, wait_until="commit", timeout=int(start_s * 1000))
        except Exception:
            if host not in (page.url or ""):
                continue                                   # never got there: try once more
        try:
            page.bring_to_front()                          # a hidden tab in a minimised Edge may never finish drawing
        except Exception:
            pass
        waited = 0.0
        while waited < ready_s:
            try:
                if _needs_login(page) or button.count() or (ready is not None and ready()):
                    return True
            except Exception:
                pass
            page.wait_for_timeout(1000)
            waited += 1
    return False


# ---- threaded owner of the real browser ----------------------------------------------------

def edge_path(configured: str = "") -> str | None:
    """Where Microsoft Edge (or, as a fallback, Chrome) is installed."""
    import os
    import shutil

    if configured:
        return configured if Path(configured).expanduser().exists() or shutil.which(configured) else None
    env = os.environ
    cands = [Path(env.get(k, "")) / sub for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
             for sub in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe") if env.get(k)]
    cands += [Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
              Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    for c in cands:
        if c.is_file():
            return str(c)
    for name in ("msedge", "microsoft-edge", "microsoft-edge-stable", "google-chrome", "chromium"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def find_edge(configured: str = "") -> str | None:
    """Where Microsoft Edge itself is installed (never Chrome: see chrome_path)."""
    import os
    import shutil

    if configured:
        return configured if Path(configured).expanduser().exists() or shutil.which(configured) else None
    env = os.environ
    cands = [Path(env[k]) / r"Microsoft\Edge\Application\msedge.exe"
             for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if env.get(k)]
    cands.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
    for c in cands:
        if c.is_file():
            return str(c)
    for name in ("msedge", "microsoft-edge", "microsoft-edge-stable"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def chrome_path(configured: str = "") -> str | None:
    """Where Google Chrome is installed (Tony's stand-in when Edge keeps failing)."""
    import os
    import shutil

    if configured:
        return configured if Path(configured).expanduser().exists() or shutil.which(configured) else None
    env = os.environ
    cands = [Path(env[k]) / r"Google\Chrome\Application\chrome.exe"
             for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if env.get(k)]
    cands.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    for c in cands:
        if c.is_file():
            return str(c)
    for name in ("google-chrome", "google-chrome-stable", "chrome", "chromium", "chromium-browser"):
        if shutil.which(name):
            return shutil.which(name)
    return None


APP_NAMES = {"edge": "Edge", "chrome": "Chrome"}


def window_settings(bc: dict | None) -> dict:
    """Which real browser Tony works in, with its remote-control port, profile folder and configured path.
    Edge normally; Chrome when the user chose it or Edge kept failing (browser.app). Chrome gets its OWN profile
    folder and port, so it never collides with Tony's Edge window and Edge's sign-ins stay where they are."""
    from jarvis.config import expand

    bc = bc or {}
    edge_port = int(bc.get("debug_port", 9222) or 9222)
    if str(bc.get("app") or "edge").strip().lower() == "chrome":
        return {"app": "chrome", "name": "Chrome", "port": int(bc.get("chrome_debug_port") or edge_port + 1),
                "profile": str(expand(bc.get("chrome_profile_dir") or "~/.jarvis/chrome-profile")),
                "exe": str(bc.get("chrome_path") or "")}
    return {"app": "edge", "name": "Edge", "port": edge_port,
            "profile": str(expand(bc.get("edge_profile_dir") or "~/.jarvis/edge-profile")),
            "exe": str(bc.get("edge_path") or "")}


def browser_exe(app: str, configured: str = "") -> str | None:
    return chrome_path(configured) if app == "chrome" else find_edge(configured)


_NOTICE: dict = {"say": None, "pending": ""}


def set_notice(fn) -> None:
    """The runtime's way to tell the user something right away (all outputs): used when Tony switches browsers."""
    _NOTICE["say"] = fn


def announce(text: str) -> None:
    fn = _NOTICE["say"]
    if fn is not None:
        try:
            fn(text)
            return
        except Exception:
            log.exception("couldn't send the browser notice")
    _NOTICE["pending"] = text          # no runtime (plain terminal / tests): the next tool result carries it


def take_notice() -> str:
    text, _NOTICE["pending"] = _NOTICE["pending"], ""
    return text


SWITCHED_MSG = ("Sir, Microsoft Edge kept failing ({why}), so I'm working in my own Google Chrome window for now. "
                "Nothing is needed from you: when Blogger, Facebook or X asks me to sign in there, I sign in myself, "
                "and the next time I start I try Edge again first and go back to it if it works. Say “use Edge” to "
                "switch me back right away.")

BACK_MSG = ("Sir, I've gone back to Microsoft Edge ({why}): your sign-ins are there. If Edge fails again I'll move to "
            "Chrome and sign in there myself.")

# The connection to Edge itself broke (not merely a slow page): a reason to carry on in Chrome instead.
EDGE_BROKE = re.compile(r"has been closed|disconnected|target (page, context or browser )?closed|connection (closed|"
                        r"refused|reset|lost)|econnrefused|browser closed|couldn't start the browser|crashed|"
                        r"connect_over_cdp|not connected|remote-control port", re.I)


def debug_port_up(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


MEDIA_URL = re.compile(r"youtube\.com/(watch|shorts|live|playlist)|youtu\.be/|music\.youtube|spotify\.com|soundcloud\.com|"
                       r"audiomack\.com|boomplay\.com|deezer\.com|music\.apple\.com|tidal\.com|twitch\.tv|netflix\.com",
                       re.I)
_LAUNCHED = {"at": 0.0}      # when Tony last started Edge himself (its restored tabs may start playing on their own)


def _new_post_editor(url: str) -> bool:
    """Blogger's New post editor (opening it saves an EMPTY draft, every time)."""
    try:
        from jarvis import blogger_map
        return blogger_map.opens_new_editor(url)
    except Exception:
        return False


def _same_editor(before: str, after: str) -> bool:
    """The tab was already in this Blogger editor before the click (blogger_map.same_editor)."""
    if "blogger.com" not in (before or ""):
        return False
    try:
        from jarvis import blogger_map
        return blogger_map.same_editor(before, after)
    except Exception:
        return False


def never_reopen(url: str) -> bool:
    """A page Tony must never bring back by himself after Edge restarts: music/video (it starts playing on its own)
    or any post editor (Blogger's New post editor saves an empty draft each time it loads)."""
    u = url or ""
    return bool(MEDIA_URL.search(u) or EDITOR_URL.search(u) or _new_post_editor(u))


def blogger_editor_tabs(pages) -> list:
    """The tabs on a Blogger post editor (a new post's, or one with its post number). -> [(page, address)]."""
    try:
        from jarvis import blogger_map
    except Exception:
        return []
    out = []
    for p in list(pages or []):
        try:
            u = p.url or ""
        except Exception:
            continue
        if blogger_map.opens_new_editor(u) or blogger_map.EDITOR_ITEM.search(u):
            out.append((p, u))
    return out

PAUSE_JS = r"""(() => { let n = 0;
  for (const m of document.querySelectorAll('video, audio')) { if (!m.paused) { m.pause(); n++; } m.autoplay = false; }
  return n; })()"""


def quiet_media(pages, wait=None) -> int:
    """Pause any video/music that started by itself in these tabs (e.g. last night's YouTube, restored by Edge when
    Tony restarted it for a background job). Nothing the user asks to play is touched: this runs only right after
    Tony started Edge, before any request of theirs. -> how many were paused."""
    paused = 0
    for p in list(pages):
        try:
            if MEDIA_URL.search(p.url or "") or "youtube.com" in (p.url or ""):
                paused += int(p.evaluate(PAUSE_JS) or 0)
        except Exception:
            continue
    return paused


def launch_edge(exe: str, port: int, profile_dir: str, url: str = "", name: str = "Edge") -> None:
    """Start Edge (or Chrome: same switches) with remote control on 127.0.0.1 only, in Tony's own profile for it
    (your sign-ins there persist)."""
    import subprocess
    import time

    _LAUNCHED["at"] = time.time()
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    args = [exe, f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_dir}", "--no-first-run", "--no-default-browser-check",
            "--autoplay-policy=no-user-gesture-required"] + ([url] if url else [])
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if debug_port_up(port):
            return
        time.sleep(0.5)
    raise BrowserError(f"{name} started but didn't open its remote-control port. If a {name} window with this profile "
                       "was already open without it, close that window and try again.")


CONNECT_MS = 30000          # Playwright's own wait for the browser to let it connect
SLOW_CONNECT_MS = 75000     # after a connect timed out: a browser with many tabs can just be slow to answer
RESTART_GAP = 600           # Tony restarts his stuck browser window at most once per 10 minutes by himself
_STOCK_PROFILE = re.compile(r"[\\/](Microsoft[\\/]Edge|Google[\\/]Chrome|chromium)[\\/]User Data\b|"
                            r"[\\/]\.config[\\/](google-chrome|microsoft-edge|chromium)\b", re.I)


def own_profile(profile_dir: str) -> bool:
    """Is this a profile folder of Tony's own (not the browser's normal one, where the user's own windows run)?"""
    return bool(profile_dir) and not _STOCK_PROFILE.search(str(profile_dir))


def _same_dir(a: str, b: str) -> bool:
    import os
    norm = lambda x: os.path.normcase(os.path.abspath(os.path.expanduser(x.strip().strip('"'))))
    return norm(a) == norm(b)


def own_browser_processes(profile_dir: str) -> list:
    """The browser processes running Tony's own profile folder (started with --user-data-dir=<it>): never the
    user's own browser, which runs without that switch or with its normal profile."""
    if not own_profile(profile_dir):
        return []
    try:
        import psutil
    except ImportError:
        return []
    out = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            args = p.info.get("cmdline") or []
            if any(a.startswith("--user-data-dir=") and _same_dir(a.split("=", 1)[1], profile_dir) for a in args):
                out.append(p)
        except Exception:
            continue
    return out


def stop_processes(procs: list, grace: float = 8.0) -> int:
    """Close them, politely first (the browser saves its tabs), then for good. -> how many were running."""
    import subprocess
    import sys
    if not procs:
        return 0
    try:
        import psutil
    except ImportError:
        return 0
    main = [p for p in procs if not any(str(a).startswith("--type=") for a in (p.info.get("cmdline") or []))] \
        if all(hasattr(p, "info") for p in procs) else procs
    for p in main or procs:
        try:
            if sys.platform == "win32":     # WM_CLOSE: like clicking X, so the tabs come back next time
                subprocess.run(["taskkill", "/PID", str(p.pid)], capture_output=True, timeout=15)
            else:
                p.terminate()
        except Exception:
            pass
    _, alive = psutil.wait_procs(procs, timeout=grace)
    for p in alive:
        try:
            p.kill()
        except Exception:
            pass
    psutil.wait_procs(alive, timeout=5)
    return len(procs)


def stop_stray_drivers() -> int:
    """Playwright helper processes of Tony's own (children of this program) left behind by connections that hung and
    were abandoned: each holds a dead connection and memory. Only run when no connection is in use."""
    import time as _t
    try:
        import psutil
        me = psutil.Process()
        kids = [k for k in me.children(recursive=True) if "run-driver" in " ".join(k.cmdline() or [])
                and _t.time() - k.create_time() > 90]     # a fresh one may be another job's, in use right now
    except Exception:
        return 0
    return stop_processes(kids, grace=3.0) if kids else 0


LOST = re.compile(r"has been closed|disconnected|target (page, context or browser )?closed|connection (closed|refused|"
                  r"reset|lost)|econnrefused|websocket|browser unavailable|took too long to answer|pipe (closed|broken)|"
                  r"not connected|browser closed|couldn't start the browser|crashed|timeout \d+ ?ms exceeded|"
                  r"connect_over_cdp|reading from the driver|driver\.? ?$", re.I)


def lost_connection(e: Exception) -> bool:
    """The connection to the browser broke (as opposed to a page problem like 'no button 12')."""
    return bool(LOST.search(str(e)))


import contextvars

# Several tasks can use the browser at once: each works in its OWN tab (its lane), so one task never steers another's
# page. The conversation is lane "main"; a background task sets its own lane name in its thread.
LANE: contextvars.ContextVar[str] = contextvars.ContextVar("browser_lane", default="main")

TAB_FILE = Path("~/.jarvis/edge_tabs.json")     # the tabs Tony opened himself, so he finds them again after a restart


def tab_id(page) -> str:
    """The browser's own id for a tab (stays the same for as long as the tab is open). '' if it can't be read."""
    try:
        s = page.context.new_cdp_session(page)
        try:
            return str(s.send("Target.getTargetInfo")["targetInfo"]["targetId"])
        finally:
            s.detach()
    except Exception:
        return ""


class Browser:
    def __init__(self, profile_dir: str | Path, headless: bool = True, page: Any = None, run: Callable | None = None,
                 mode: str = "private", port: int = 9222, exe: str = "", app: str = "edge",
                 alt: dict | None = None, fallback: bool = True, on_switch: Callable | None = None,
                 home: dict | None = None, chrome_auto: bool = False, edge_trial: bool = False):
        self._pages: dict[str, Any] = {}  # each lane's current tab (see LANE)
        self._lane = "main"
        self.profile_dir = str(Path(profile_dir).expanduser())
        self.headless = headless
        self.mode = "edge" if str(mode).lower() in ("edge", "chrome", "yours", "real") else "private"
        self.port, self.exe = int(port or 9222), exe
        self.app = "chrome" if str(app).lower() == "chrome" else "edge"   # which real browser (mode "edge" only)
        self.alt = alt                    # Chrome's port/profile/exe, for carrying on in Chrome when Edge keeps failing
        self.fallback = fallback
        self.on_switch = on_switch        # get_browser: remembers the switch and tells the user
        self.switched = ""                # why Tony moved from Edge to Chrome (this session), "" if he didn't
        self.home = home                  # Edge's port/profile/exe: where the user's sign-ins are
        self.chrome_auto = chrome_auto    # on Chrome because Edge failed (not the user's choice)
        self.edge_trial = edge_trial      # was on Chrome because Edge failed: trying Edge again at this start
        self._edge_retried = False        # gone back to Edge once already this session
        self._fails = 0                   # Edge failing to start/connect in a row (kept across reset())
        self._page = page                 # tests inject a fake page
        self._direct = run                # tests inject a synchronous runner (bypass the thread/Playwright)
        self._q: "queue.Queue" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._err: Exception | None = None
        self._ctx = None
        self._gen = 0                     # bumped by reset(): an older browser thread's results are ignored
        self.last_url = ""                # the page Tony was last on (reopened if Edge had to be restarted)
        self.click_from = ""              # the address the tab was on just before Tony's last click
        self.reconnected = False
        self.started = False
        self._mine: list = []             # tabs Tony opened himself (reused, so repeated looks don't pile up tabs)
        # get_browser sets this: guard(browser, landed_url, clicked, back=...) -> note. It's asked about EVERY page an
        # address, a background look or a click lands on, so no caller (chat, page watch, scheduled job, redirect) can
        # leave Blogger's New post editor open and its empty draft behind (blogger_map.leave_new_editor).
        self.guard: Callable | None = None
        # tabs Edge reopened by itself on a Blogger post editor when Tony started it: (tab id, address), checked by
        # the guard on the next browser step (a restored New post editor saves an empty draft as it loads)
        self._restored: list = []
        self._restored_lock = threading.Lock()
        self._connect_ms = CONNECT_MS
        self._restarted_at = 0.0
        self._restart_note = ""           # what the last restart did (for the error, if it didn't help)
        self.stuck = ""                   # why the browser couldn't be reached at the last try ('' once it works)

    @property
    def app_name(self) -> str:
        return APP_NAMES.get(self.app, "Edge")

    def use_chrome(self, why: str, reset: bool = True) -> bool:
        """Edge keeps failing: carry on in Google Chrome, in Tony's own Chrome profile (its own port too, so it never
        collides with Edge). Nothing of Edge's is closed or changed; its sign-ins simply aren't in Chrome, which the
        user is told (on_switch). -> False when it can't (already Chrome, private mode, switched off, no Chrome)."""
        if self.mode != "edge" or self.app == "chrome" or not self.fallback or not self.alt:
            return False
        if not chrome_path(str(self.alt.get("exe") or "")):
            return False
        log.warning("Edge kept failing (%s): switching to Google Chrome", why)
        self.app = "chrome"
        self.port = int(self.alt.get("port") or self.port + 1)
        self.profile_dir = str(Path(str(self.alt.get("profile") or "~/.jarvis/chrome-profile")).expanduser())
        self.exe = str(self.alt.get("exe") or "")
        self._fails = 0
        self.switched = why
        self.chrome_auto = True
        trial, self.edge_trial = self.edge_trial, False
        if self.on_switch is not None:
            try:                               # Edge still failing at a fresh try: the user was told already
                self.on_switch("chrome", why, quiet=True) if trial else self.on_switch("chrome", why)
            except Exception:
                log.exception("couldn't record the switch to Chrome")
        if reset:
            self.reset()
        return True

    def back_to_edge(self, why: str) -> bool:
        """On Chrome only because Edge failed, and a site wants a sign-in that's in Edge: go back to Edge (once per
        session, so a still-broken Edge can't bounce Tony to and fro). -> False when that doesn't apply."""
        if (self.mode != "edge" or self.app != "chrome" or not self.chrome_auto or self._edge_retried
                or not self.home or not find_edge(str(self.home.get("exe") or ""))):
            return False
        self._edge_retried = True
        log.warning("back to Edge (%s)", why)
        self.app = "edge"
        self.port = int(self.home.get("port") or 9222)
        self.profile_dir = str(Path(str(self.home.get("profile") or "~/.jarvis/edge-profile")).expanduser())
        self.exe = str(self.home.get("exe") or "")
        self._fails = 0
        if self.on_switch is not None:
            try:
                self.on_switch("edge", why)
            except Exception:
                log.exception("couldn't record the switch back to Edge")
        self.reset()
        return True

    def on_page(self, fn: Callable[[Any], Any], retry: bool = False) -> Any:
        """Run fn(page) on the current tab (for steps of their own, like signing in to a site)."""
        return self._call(fn, retry=retry)

    def _start_real(self, pw):
        """Connect to Tony's real browser window, opening it if it isn't running. -> (cdp, relaunched)."""
        relaunched = False
        if not debug_port_up(self.port):
            exe = browser_exe(self.app, self.exe)
            if not exe:
                raise BrowserError(("Google Chrome" if self.app == "chrome" else "Microsoft Edge")
                                   + f" isn't installed where I can find it; set browser.{self.app}_path")
            launch_edge(exe, self.port, self.profile_dir, name=self.app_name)
            relaunched = True
        url = f"http://127.0.0.1:{self.port}"
        if self._connect_ms != CONNECT_MS:           # (Playwright's own default otherwise)
            return pw.chromium.connect_over_cdp(url, timeout=self._connect_ms), relaunched
        return pw.chromium.connect_over_cdp(url), relaunched

    def restart_window(self, force: bool = False) -> str:
        """Tony's own browser window answers on its port but won't let him connect (a tab hung, too many tabs, a
        half-closed browser): close it and let the next step start it again, same profile, so sign-ins and tabs come
        back. Only processes running Tony's own profile folder are touched. -> what was done ('' = nothing)."""
        import time as _t
        if self.mode != "edge" or self._direct is not None or not own_profile(self.profile_dir):
            return ""
        if not force and _t.time() - self._restarted_at < RESTART_GAP:
            return ""
        self._restarted_at = _t.time()
        self.reset()
        drivers = stop_stray_drivers()
        procs = own_browser_processes(self.profile_dir)
        stop_processes(procs)
        for _ in range(20):
            if not debug_port_up(self.port):
                break
            self._sleep(0.5)
        log.warning("restarted my %s window (%d processes, %d stray Playwright helpers)", self.app_name, len(procs),
                    drivers)
        if not procs:
            did = f"cleared {drivers} stuck connection helper(s) of mine" if drivers else ""
        else:
            did = f"restarted my {self.app_name} window, which had stopped answering (same sign-ins; its tabs come back)"
        self._restart_note = did
        return did

    @property
    def _page(self):
        return self._pages.get(self._lane)

    @_page.setter
    def _page(self, page) -> None:
        if page is None:
            self._pages.pop(self._lane, None)
        else:
            self._pages[self._lane] = page

    def release_lane(self, lane: str) -> None:
        """A task has finished: its tab goes back to being one of Tony's tabs anyone may reuse."""
        if lane != "main":
            self._pages.pop(lane, None)

    _sleep = staticmethod(__import__('time').sleep)

    # submit a page-op to whichever execution model is in use, block for its result
    def _call(self, fn: Callable[[Any], Any], timeout: float = 180, retry: bool = True) -> Any:
        """Run fn(page) on the browser thread. If the connection to the browser broke (Edge closed, crashed or
        updated, the page hung), reconnect (reopening Edge if needed) and, for steps that are safe to repeat, try
        once more. Clicks/typing/downloads aren't repeated blindly: the error says to check the page first."""
        if self._direct is not None:
            self._lane = LANE.get()
            return self._direct(lambda: fn(self._page))
        try:
            result = self._call_once(fn, timeout)
            self.stuck = ""
            return result
        except BrowserError as e:
            if not lost_connection(e):
                raise
            first = e
        log.warning("browser connection lost (%s); reconnecting", str(first)[:200])
        if re.search(r"connect_over_cdp.*timeout|timeout.*connect_over_cdp", str(first), re.I | re.S):
            self._connect_ms = SLOW_CONNECT_MS     # it answers on its port but slowly: give it longer
        self.reset()
        if not retry:
            raise BrowserError(f"the browser connection broke ({str(first)[:160]}). I've reconnected now, but that step "
                               "may not have happened: read the page (browser_read / browser_tabs) and do it again if "
                               "needed") from first
        last = first
        for pause in (1.0, 3.0, 6.0):          # Edge can take several seconds to come back up and re-expose CDP
            try:
                result = self._call_once(fn, timeout)
                self.reconnected, self.stuck, self._connect_ms = True, "", CONNECT_MS
                return result
            except BrowserError as e:
                last = e
                if not lost_connection(e):
                    raise
                self._sleep(pause)
                self.reset()
        restarted = self.restart_window()     # still no way in: restart Tony's own window (once per 10 minutes)
        if restarted:
            try:
                result = self._call_once(fn, timeout)
                self.reconnected, self.stuck, self._connect_ms = True, "", CONNECT_MS
                announce(f"Sir, my {self.app_name} window had stopped answering, so I {restarted.split(', which')[0]}"
                         ". It's working again.")
                return result
            except BrowserError as e:
                last = e
        if self.app == "edge" and EDGE_BROKE.search(f"{first} {last}") and \
                self.use_chrome("my connection to it kept breaking: " + " ".join(str(last).split())[:120]):
            try:                                   # Edge itself is the problem: the same step, once, in Chrome
                result = self._call_once(fn, timeout)
                self.reconnected = True
                return result
            except BrowserError as e:
                last = e
        self.stuck = " ".join(str(last).split())[:200]
        import time as _t
        recent = self._restart_note and _t.time() - self._restarted_at < RESTART_GAP
        done = (f" I already {restarted}, and it still wouldn't connect." if restarted else
                f" I {self._restart_note.split(', which')[0]} a few minutes ago, so I haven't done it again yet."
                if recent else "")
        raise BrowserError(f"the browser connection broke and reconnecting didn't fix it after several tries: "
                           f"{str(last)[:160]}.{done} This is mine to fix: run fix_problems (action='fix'), which "
                           f"restarts my own {self.app_name} window and clears stuck connections, then try this again. "
                           "Don't ask the user to close windows") from last

    def _call_once(self, fn: Callable[[Any], Any], timeout: float) -> Any:
        self._ensure()
        self._settle_restored()
        box: dict = {"done": threading.Event()}
        self._q.put((fn, box, LANE.get()))                   # the op runs in the CALLER's lane (its own tab)
        if not box["done"].wait(timeout):
            raise BrowserError("the browser took too long to answer (the page may be stuck)")
        if "error" in box:
            raise BrowserError(str(box["error"]))
        return box.get("result")

    def reset(self) -> None:
        """Let go of the current browser connection (a stuck one is simply abandoned) so the next step starts fresh.
        In Edge mode the user's Edge window and its sign-ins are untouched."""
        if self._direct is not None:
            return
        old_q, old_thread = self._q, self._thread
        if old_thread is not None and old_thread.is_alive():
            old_q.put(None)                      # exits if it's idle; a stuck one is left behind (daemon thread)
        self._gen += 1
        self._q = queue.Queue()
        self._ready = threading.Event()
        self._err = None
        self._ctx = None
        self._pages = {}
        self._mine = []
        self._thread = None
        self.started = False

    def _ensure(self) -> None:
        if self.started:
            if self._err:
                raise BrowserError(f"browser unavailable: {self._err}")
            return
        part = have_playwright()                 # a missing part is installed here, before anything waits on it
        if part:
            self.started = False
            raise BrowserError("couldn't start the browser: my browser part (Playwright) is missing and " + part
                               + ". Edge and its sign-ins are fine: only my connection to it is missing")
        self.started = True
        self._thread = threading.Thread(target=self._loop, args=(self._q, self._ready, self._gen), daemon=True,
                                        name="browser")
        self._thread.start()
        self._ready.wait(90)                     # (Edge failing, then Chrome starting, can take a while)
        if self._err and self.mode != "edge" and re.search(r"Executable doesn't exist|playwright install", str(self._err)):
            fixed = install_chromium()            # private mode's own browser was never downloaded: get it, once
            if fixed is True:
                self.reset()
                return self._ensure()
            self._err = f"{self._err}. I tried to download it and that failed: {fixed}"
        if self._err:
            raise BrowserError("couldn't start the browser: " + str(self._err).rstrip("."))

    def _loop(self, q: "queue.Queue", ready: threading.Event, gen: int) -> None:
        """The browser thread. Everything it owns is local, so an abandoned thread can't touch a newer one's state."""
        pw = ctx = cdp = None
        relaunched = False
        try:
            from playwright.sync_api import sync_playwright

            pw = sync_playwright().start()
            if self.mode == "edge":
                try:
                    cdp, relaunched = self._start_real(pw)
                except Exception as e:
                    if self.app != "edge" or gen != self._gen:
                        raise
                    self._fails += 1                   # Edge missing, or failing to start/connect twice running:
                    missing = not find_edge(self.exe)  # carry on in Chrome (the user is told)
                    why = ("Edge isn't installed" if missing else
                           "it wouldn't start or let me connect: " + " ".join(str(e).split())[:120])
                    if not (missing or self._fails >= 2 or self.edge_trial) or not self.use_chrome(why, reset=False):
                        raise
                    cdp, relaunched = self._start_real(pw)
                self._fails = 0
                if self.edge_trial and self.app == "edge" and gen == self._gen:
                    self.edge_trial = False            # Edge works again: back on it for good (and the user is told)
                    if self.on_switch is not None:
                        try:
                            self.on_switch("edge", "it works again")
                        except Exception:
                            log.exception("couldn't record the switch back to Edge")
                ctx = cdp.contexts[0] if cdp.contexts else cdp.new_context()
                page = ctx.pages[-1] if ctx.pages else ctx.new_page()
                if relaunched and self.last_url and gen > 0 and not never_reopen(self.last_url):
                    try:                                  # Edge had closed: bring back the page they were on (never
                        page.goto(self.last_url, wait_until="domcontentloaded", timeout=45000)   # music/video, which
                    except Exception:                     # starts playing, nor a post editor: Blogger's New post
                        log.warning("couldn't reopen %s after relaunching Edge", self.last_url)  # one = empty draft)
                import time as _time
                if _time.time() - _LAUNCHED["at"] < 90:   # Tony started Edge just now: whatever it restored and
                    for wait_ms in (3000, 4000):          # started playing by itself is paused again
                        try:
                            page.wait_for_timeout(wait_ms)
                        except Exception:
                            pass
                        n = quiet_media(ctx.pages)
                        if n:
                            log.warning("paused %d video(s) that started by themselves when Edge was reopened", n)
                if relaunched and gen == self._gen:       # Tony started Edge: any tab it restored on a Blogger
                    found = [(tab_id(p), u) for p, u in blogger_editor_tabs(ctx.pages)]   # editor is checked by the
                    with self._restored_lock:                                            # guard on the next step
                        self._restored = found
            else:
                Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
                ctx = pw.chromium.launch_persistent_context(self.profile_dir, headless=self.headless,
                                                            accept_downloads=True)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
        except Exception as e:  # playwright missing, chromium missing, launch failed
            if gen == self._gen:
                self._err = e
            ready.set()   # report the failure first: letting go below must never hold up whoever is waiting
            try:   # let go of what did start: each Playwright left running is a ~120 MB process until Tony restarts
                if ctx is not None and self.mode != "edge":
                    ctx.close()
                if pw is not None:
                    pw.stop()
            except Exception:
                pass
            return
        if gen == self._gen:
            if gen > 0 and not (self.mode == "edge" and relaunched):   # reconnected to the same Edge: the tab Tony
                page = self._best_page(list(ctx.pages)) or page        # was on, not whichever tab is last
            self._ctx, self._page = ctx, page
            if self.mode == "edge":
                self._adopt(ctx)
        ready.set()
        while True:
            item = q.get()
            if item is None:
                break
            fn, box, lane = item if len(item) == 3 else (*item, "main")
            self._lane = lane
            try:
                if cdp is not None and not cdp.is_connected():
                    raise BrowserError("the browser has been disconnected")
                pages = ctx.pages
                if self._page is None or self._page not in pages or self._page.is_closed():
                    if lane == "main":                       # only ever a page of THIS connection
                        self._page = self._best_page(list(pages)) or ctx.new_page()
                    else:                                    # a task's first browser step: a tab of its own
                        self._page = self._my_tab(list(pages)) or ctx.new_page()
                        self._own(self._page)
                box["result"] = fn(self._page)
                self._remember_url()
            except Exception as e:
                box["error"] = e
            finally:
                box["done"].set()
        try:
            if self.mode != "edge":
                ctx.close()    # in Edge mode never close YOUR browser: just let go of it
            pw.stop()
        except Exception:
            pass

    # ---- Tony's own tabs: reused, never piled up -------------------------------------------------------------
    def _tab_file(self) -> Path | None:
        if self._direct is not None:
            return None
        f = TAB_FILE.expanduser()
        return f.with_name("chrome_tabs.json") if self.app == "chrome" else f

    def _save_tabs(self) -> None:
        f = self._tab_file()
        if f is None:
            return
        try:
            ids = [i for i in (tab_id(p) for p in self._mine) if i]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(ids), encoding="utf-8")
        except Exception:
            log.debug("couldn't save my tab list", exc_info=True)

    def _own(self, page) -> None:
        if page not in self._mine:
            self._mine.append(page)
            self._save_tabs()

    def _adopt(self, ctx) -> None:
        """After a restart: the tabs Tony opened before are still his (so he reuses them instead of opening more)."""
        f = self._tab_file()
        try:
            ids = set(json.loads(f.read_text(encoding="utf-8"))) if f is not None and f.is_file() else set()
        except Exception:
            ids = set()
        if ids:
            self._mine = [p for p in ctx.pages if tab_id(p) in ids]

    def _my_tab(self, pages: list, for_url: str = ""):
        """One of Tony's own open tabs to work in (never a post editor someone may be typing in)."""
        self._mine = [p for p in self._mine if p in pages and not p.is_closed()]
        taken = [p for lane, p in self._pages.items() if lane != self._lane]     # another task's tab: never
        ok = [p for p in self._mine if not EDITOR_URL.search(p.url or "") and not any(p is t for t in taken)]
        if self._page is not None and any(self._page is p for p in ok):
            return self._page
        return ok[-1] if ok else None

    def _best_page(self, pages: list):
        """The tab to carry on in when Tony has lost track of his (after reconnecting to Edge): the one on the page he
        was last on, else the last real page; a blank tab (about:blank, a new-tab page) only if there's nothing else.
        (It used to be simply the last tab, so a read or screenshot right after a reconnect could land on a blank one.)"""
        if not pages:
            return None
        def url(p) -> str:
            try:
                return p.url or ""
            except Exception:
                return ""
        if self.last_url:
            same = [p for p in pages if url(p) == self.last_url]
            if same:
                return same[-1]
        real = [p for p in pages if url(p).startswith(("http://", "https://", "file:"))]
        return (real or pages)[-1]

    def read_tab(self, url_prefix: str) -> dict:
        """Read the tab that's on `url_prefix` (Tony's own first) and carry on in it: for checking the page he just
        opened even if the browser lost track of which tab is current."""
        def go(ctx):
            pages = list(ctx.pages)
            mine = [p for p in self._mine if p in pages]
            page = next((p for p in mine[::-1] + pages[::-1] if (p.url or "").startswith(url_prefix)), None)
            if page is None:
                raise BrowserError(f"no tab is on {url_prefix}")
            self._page = page
            return op_read(page)
        return self._ctx_call(go)

    def _remember_url(self) -> None:
        try:
            url = self._page.url if self._page is not None else ""
        except Exception:
            return
        if url and url.startswith("http") and not _new_post_editor(url):   # (a New post editor is never a page to
            self.last_url = url                                             #  come back to: it saves an empty draft)

    def _settle_restored(self) -> None:
        """Right after Tony started Edge: each tab it restored on a Blogger post editor goes past the landing guard,
        which takes a New post editor (or a brand-new empty draft's) to a blank page and deletes the empty draft
        Blogger saved as it loaded. A real post's editor is left alone."""
        with self._restored_lock:
            todo, self._restored = self._restored, []
        if not todo or self.guard is None:
            return
        for tid, url in todo:
            try:
                note = self.guard(self, url, "", back=lambda t=tid, u=url: self._blank_tab(t, u), click=False)
            except Exception:
                log.warning("browser: the landing guard failed on a restored tab (%s)", url, exc_info=True)
                continue
            if note:
                log.warning("browser: a tab %s restored by itself was on %s: %s", self.app_name, url, note)

    def _blank_tab(self, tid: str, url: str) -> str:
        """Take that one tab (found by its id, else by its address) to a blank page; it stays open and no other tab
        is touched. -> the address it was on just before ('' if it's gone)."""
        def go(ctx):
            pages = list(getattr(ctx, "pages", None) or [])
            page = next((p for p in pages if tab_id(p) == tid), None) if tid else None
            if page is None:
                page = next((p for p in pages if (p.url or "") == url), None)
            if page is None:
                return ""
            seen = page.url or url
            page.goto("about:blank")
            return seen
        return self._ctx_call(go, retry=False)

    def _ctx_call(self, fn: Callable[[Any], Any], retry: bool = True) -> Any:
        """Run fn(context) on the browser thread (tab operations)."""
        if self._direct is not None:
            self._lane = LANE.get()
            return self._direct(lambda: fn(self._fake_ctx))
        return self._call(lambda p: fn(self._ctx), retry=retry)

    _fake_ctx = None

    # public API
    def goto(self, url: str, new_tab: bool | str | None = None) -> dict:
        """In Edge mode pages open in TONY'S OWN tab (a new one only if he has none yet), so your tabs are never
        navigated away from and his don't pile up. new_tab="new" forces another tab; False = the current page."""
        if new_tab is None:
            new_tab = self.mode == "edge"
        if not new_tab:
            return self._guarded(self._call(lambda p: op_goto(p, url)))

        force_new = new_tab == "new"

        def go(ctx):
            page = None if force_new else self._my_tab(list(ctx.pages))   # his own tab again: tabs don't pile up
            if page is None:
                page = ctx.new_page()
                self._own(page)
            else:
                try:
                    page.bring_to_front()
                except Exception:
                    pass
            self._page = page
            return op_goto(page, url)
        return self._guarded(self._ctx_call(go))

    def close_tabs(self, match: Callable[[str, str], bool]) -> list[str]:
        """Close the tabs whose (address, title) match. Always leaves at least one tab open. -> what was closed."""
        def go(ctx):
            closed = []
            for p in list(ctx.pages):
                if len(ctx.pages) <= 1:
                    break
                try:
                    url, title = p.url or "", p.title()
                    if match(url, title):
                        p.close()
                        closed.append(title or url)
                except Exception:
                    continue
            self._mine = [p for p in self._mine if p in ctx.pages and not p.is_closed()]
            self._save_tabs()
            if self._page is None or self._page not in ctx.pages:
                self._page = ctx.pages[-1] if ctx.pages else None
            return closed
        return self._ctx_call(go, retry=False)

    def look_and_close(self, url: str, js: str, wait_ms: int = 1500) -> Any:
        """Open `url` in a NEW background tab of Tony's own, run `js` on it, close that tab (only that one: the user's
        tabs and the tab Tony works in are untouched). For quick looks such as a web search. -> what `js` returned."""
        def go(ctx):
            page = ctx.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                if wait_ms:
                    page.wait_for_timeout(wait_ms)
                return page.evaluate(js)
            finally:
                try:
                    page.close()
                except Exception:
                    pass
        return self._ctx_call(go, retry=True)

    def open_in_tab(self, url: str, reuse: str = "", front: bool = True, wait_ms: int = 0) -> dict:
        """Open `url` in a tab Tony opened before whose address starts with `reuse` (never a post/page editor), or in
        a tab that's already on exactly this page, else in a new tab, so repeated looks don't pile up tabs.
        front=False is a look in the background: the tab Tony (and you) were working in stays the current one."""
        def go(ctx):
            pages = list(ctx.pages)
            self._mine = [p for p in self._mine if p in pages and not p.is_closed()]
            ok = lambda u: bool(u) and not EDITOR_URL.search(u)
            page = (next((p for p in self._mine if reuse and ok(p.url) and p.url.startswith(reuse)), None)
                    or next((p for p in pages if ok(p.url) and p.url.split("#")[0].rstrip("/") == url.rstrip("/")),
                            None))
            if page is None and front:                   # no tab on that site yet: his working tab, not a new one
                page = self._my_tab(pages)
            if page is None:
                page = ctx.new_page()
                self._own(page)
            prev = self._page
            if front:
                try:
                    page.bring_to_front()
                except Exception:
                    pass
            r = op_goto(page, url)
            if wait_ms:
                page.wait_for_timeout(wait_ms)
                r = _page(page, popups=r.get("popups"))
            self._page = page if front else prev
            return r
        return self._guarded(self._ctx_call(go), front=front)

    def screenshot_tab(self, url_prefix: str, path: str) -> str:
        """Bring the tab that's on `url_prefix` to the front and photograph it."""
        def shot(ctx):
            pages = [p for p in self._mine if p in ctx.pages] + list(ctx.pages)
            page = next((p for p in pages if (p.url or "").startswith(url_prefix)), None)
            if page is None:
                raise BrowserError(f"no tab is on {url_prefix}")
            try:
                page.bring_to_front()
            except Exception:
                pass
            page.wait_for_timeout(1500)
            return op_screenshot(page, path)
        return self._ctx_call(shot)

    def tabs(self) -> list[dict]:
        return self._ctx_call(op_tabs)

    def switch(self, which: str) -> dict:
        def sw(ctx):
            i = find_tab(op_tabs(ctx), which)
            page = ctx.pages[i]
            try:
                page.bring_to_front()
            except Exception:
                pass
            self._page = page
            return {"n": i + 1, **op_read(page)}   # op_read settles first: a just-signed-in page may still load
        return self._ctx_call(sw)

    def read(self) -> dict:
        return self._call(op_read)

    def click(self, target: str) -> dict:
        seen: dict = {}

        def go(p):
            try:
                seen["was"] = p.url or ""
            except Exception:
                pass
            return op_click(p, target)
        r = self._call(go, retry=False)
        self.click_from = seen.get("was", "")
        if _same_editor(self.click_from, r.get("url") if isinstance(r, dict) else ""):
            return r            # the tab was already in that editor (the user's own New post / New page): not opened now
        return self._guarded(r, clicked=str(target) if not str(target).strip().isdigit() else "", click=True)

    def _guarded(self, r: Any, clicked: str = "", click: bool = False, front: bool = True) -> Any:
        """Ask the guard about the page `r` landed on; when it took the tab off that page, the result says so
        ("left_editor") and, for the tab in front, shows where the tab is now."""
        landed = r.get("url") if isinstance(r, dict) else ""
        if self.guard is None or not landed:
            return r
        try:
            note = self.guard(self, landed, clicked, back=lambda: self.leave(landed, go_back=click), click=click)
        except Exception:
            log.warning("browser: the landing guard failed on %s", landed, exc_info=True)
            return r
        if not note:
            return r
        now: dict = {}
        if front:
            try:
                now = self.read()
            except Exception:
                now = {}
        return {**r, **now, "url": now.get("url") or "about:blank", "left_editor": note} if front \
            else {**r, "left_editor": note}

    def leave(self, url: str, go_back: bool = False) -> str:
        """Take the tab that's on `url` off it (a page nobody wanted, like a New post editor): back to the page the
        click came from, else a blank page; never back to an address that would redirect there again. The tab stays
        open. -> the address the tab was on just before (it may have gained the new post's number by then)."""
        base = url.split("#")[0].split("?")[0].rstrip("/")

        def go(ctx):
            pages = list(getattr(ctx, "pages", None) or [])
            page = (next((p for p in pages if (p.url or "") == url), None)
                    or next((p for p in self._mine + pages if (p.url or "").startswith(base)), None)
                    or self._page)
            if page is None:
                return ""
            seen = page.url or url
            if go_back:
                try:
                    page.go_back(wait_until="domcontentloaded", timeout=20000)
                except Exception:
                    pass
            now = page.url or ""
            if not go_back or now == seen or EDITOR_URL.search(now) or re.search(r"blogger\.com/.*/earnings\b", now):
                page.goto("about:blank")
            return seen
        return self._ctx_call(go, retry=False)

    def press(self, key: str) -> dict:
        """Press a key on the page ('Escape' closes an open menu)."""
        def go(p):
            p.keyboard.press(key)
            p.wait_for_timeout(300)
            return _page(p, 3000)
        return self._call(go, retry=False)

    def type(self, target: str, text: str, submit: bool = False) -> dict:
        return self._call(lambda p: op_type(p, target, text, submit), retry=False)

    def back(self) -> dict:
        return self._call(op_back)

    def scroll(self, direction: str = "down") -> dict:
        return self._call(lambda p: op_scroll(p, direction))

    def links(self, limit: int = 40) -> list[dict]:
        return self._call(lambda p: op_links(p, limit))

    def play(self, url: str) -> dict:
        """Play a video in a visible tab: reuses Tony's YouTube tab if there is one, else opens a new tab."""
        def go(ctx):
            page = None
            for p in getattr(ctx, "pages", []):
                try:
                    if "youtube.com/" in p.url and not p.is_closed():
                        page = p
                        break
                except Exception:
                    continue
            page = page or ctx.new_page()
            try:
                page.bring_to_front()
            except Exception:
                pass
            self._page = page
            return op_play_video(page, url)
        return self._ctx_call(go)

    def verify_shared(self, network: str, marks: list[str]) -> bool:
        """Is the post already on the user's own Facebook/X? (in a tab of its own, closed afterwards)"""
        def go(ctx):
            page = ctx.new_page()
            try:
                return op_verify_shared(page, network, marks)
            finally:
                try:
                    page.close()
                except Exception:
                    pass
        return bool(self._ctx_call(go))

    def share(self, network: str, url: str, text: str, title: str = "") -> dict:
        """Share in a new tab; the tab is closed after posting, left open if the user must sign in there. When the
        site doesn't confirm, Tony looks at the user's profile to see whether the post is there."""
        def go(ctx):
            page = ctx.new_page()
            r = op_share(page, network, url, text)
            if r["status"] in ("unconfirmed", "failed", "blocked"):
                r["screenshot"] = _evidence(page, network)
            if r["status"] == "unconfirmed":
                r["status"] = "posted" if op_verify_shared(page, network, verify_marks(url, title, text)) else "failed"
                if r["status"] == "failed":
                    r["detail"] = "pressed Post, but the post isn't on your profile"
            if r["status"] != "login":
                try:
                    if not page.is_closed():
                        page.close()
                except Exception:
                    pass
            return r
        return self._ctx_call(go, retry=False)

    def download(self, target: str, audio_dir: Path, other_dir: Path) -> dict:
        return self._call(lambda p: op_download(p, target, audio_dir, other_dir), retry=False)

    def screenshot(self, path: str) -> str:
        return self._call(lambda p: op_screenshot(p, path))

    def snapshots(self, max_parts: int = 3) -> list[bytes]:
        return self._call(lambda p: op_snapshots(p, max_parts))

    def close(self) -> None:
        if self._direct is not None:
            return
        if self.started and self._thread and self._thread.is_alive():
            self._q.put(None)
            self._thread.join(10)
        self.started = False


def have_playwright(progress=None) -> str:
    """Playwright (how Tony drives Edge) must be importable: install it from his own parts list if it isn't.
    -> "" when it's there, else why it couldn't be installed."""
    import importlib.util
    if importlib.util.find_spec("playwright") is not None:
        return ""
    from jarvis import parts
    if progress is None:
        try:
            from jarvis import channels
            progress = channels.progress
        except Exception:
            progress = None
    ok, what = parts.ensure_module("playwright", progress=progress)
    if ok:
        log.warning("browser: %s", what)
        return ""
    return what or "it couldn't be installed"


_CHROMIUM: dict = {"tried": 0.0, "why": ""}


def install_chromium(runner=None) -> "bool | str":
    """Private mode drives Playwright's own Chromium: download it (once per half hour at most). -> True or why not."""
    import subprocess
    import sys
    if time.time() - _CHROMIUM["tried"] < 1800:
        return _CHROMIUM["why"] or "it was tried a few minutes ago"
    _CHROMIUM["tried"] = time.time()
    try:
        p = (runner or subprocess.run)([sys.executable, "-m", "playwright", "install", "chromium"], capture_output=True,
                                       text=True, timeout=900)
        ok, out = p.returncode == 0, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        ok, out = False, str(e)
    _CHROMIUM["why"] = "" if ok else " ".join(out.split())[-300:]
    return True if ok else (_CHROMIUM["why"] or "no reason given")


def get_browser(ctx) -> Browser:
    """One Browser per session, cached on the shared SkillContext."""
    from jarvis.config import expand

    b = getattr(ctx, "_browser", None)
    if b is None:
        bc = (ctx.config or {}).get("browser", {})
        mode = str(bc.get("mode", "private"))
        win = window_settings(bc)
        chrome = window_settings({**bc, "app": "chrome"})
        home = window_settings({**bc, "app": "edge"})
        auto = _chrome_auto(bc)
        # on Chrome only because Edge failed (maybe days ago): each start tries Edge first, where the sign-ins are
        trial = mode == "edge" and auto and win["app"] == "chrome" and bool(find_edge(str(home.get("exe") or "")))
        if trial:
            win, auto = home, False
        prof = win["profile"] if mode == "edge" else expand(bc.get("profile_dir", "~/.jarvis/browser-profile"))
        b = Browser(prof, bool(bc.get("headless", True)), mode=mode, port=win["port"], exe=win["exe"],
                    app=win["app"], alt=chrome, fallback=bool(bc.get("chrome_fallback", True)),
                    on_switch=lambda app, why, quiet=False: switched_to(ctx, app, why, quiet=quiet),
                    home=home, chrome_auto=auto, edge_trial=trial)
        ctx._browser = b
    if getattr(b, "guard", "") is None:
        b.guard = landing_guard(ctx)
    return b


def _chrome_auto(bc: dict) -> bool:
    """Is Tony on Chrome only because Edge failed? Versions before browser.chrome_auto existed saved just
    browser.app=chrome when Edge failed, so Chrome with no chrome_auto setting counts as automatic."""
    val = bc.get("chrome_auto")
    if val is None:
        return str(bc.get("app") or "").lower() == "chrome"
    return val is True or str(val).strip().lower() in ("true", "yes", "1")


def switched_to(ctx, app: str, why: str = "", quiet: bool = False) -> None:
    """Tony moved to another browser by himself (Edge kept failing): remember it (stays after a restart) and tell
    the user, once, that the sites must be signed in to again there."""
    cfg = ctx.config if ctx.config is not None else {}
    bc = cfg.setdefault("browser", {})
    bc["app"], bc["chrome_auto"] = app, app == "chrome"
    try:
        from jarvis.config import set_user_setting
        set_user_setting("browser.app", app)
        set_user_setting("browser.chrome_auto", "true" if app == "chrome" else "false")
    except Exception:
        log.exception("couldn't save browser.app")
    if quiet:
        return
    if app == "chrome":
        announce(SWITCHED_MSG.format(why=why or "it kept failing"))
    else:
        announce(BACK_MSG.format(why=why or "your sign-ins are there"))


def landing_guard(ctx) -> Callable:
    """The check every page Tony's browser lands on goes through (Browser.guard), bound to this session."""
    def guard(browser, landed: str, clicked: str = "", back=None, click: bool = False) -> str:
        from jarvis import blogger_map as bm
        return bm.leave_new_editor(ctx, browser, landed, clicked, back=back, click=click)
    return guard
