"""The assistant on Telegram: chat by text or voice note, approve risky actions and blog drafts with buttons, and receive
proactive messages (morning plan question, deadline warnings, follow-ups, reminders) on your phone.

Setup: create a bot with @BotFather, `export TELEGRAM_BOT_TOKEN=...`, run `jarvis telegram` (or `jarvis --telegram`
alongside the terminal). On first start the service prints a pairing code; send `/pair <code>` to your bot from your
phone. Only paired accounts (or `telegram.allowed_user_ids`) can talk to it.

Uses long polling, so it works behind home routers with no public address."""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from jarvis import channels
from jarvis.speech import TranscriptionError, transcribe

log = logging.getLogger(__name__)
MAX_LEN = 4000
WAIT_FOR_USER = 600  # seconds to wait for a button press / answer

_YES = {"yes", "yep", "yeah", "yup", "y", "ok", "okay", "sure", "allow", "approve", "approved", "confirm", "confirmed",
        "proceed", "go", "go ahead", "do it", "affirmative", "please do", "yes please"}
_NO = {"no", "nope", "nah", "n", "deny", "denied", "cancel", "cancelled", "stop", "don't", "dont", "do not", "negative",
       "never", "no thanks", "no thank you"}


def parse_yes_no(text: str) -> bool | None:
    """Read a plain yes/no (typed or transcribed from voice). None when it isn't a clear yes or no,
    and 'both' counts as unclear — so an ambiguous answer never approves."""
    import re

    t = re.sub(r"[^a-z' ]", " ", (text or "").lower())
    t = f" {' '.join(t.split())} "
    yes = any((f" {p} " in t) for p in _YES)
    no = any((f" {p} " in t) for p in _NO)
    if yes == no:
        return None
    return yes


class TelegramAPI:
    def __init__(self, token: str, client: httpx.Client | None = None):
        self.base = f"https://api.telegram.org/bot{token}"
        self.file_base = f"https://api.telegram.org/file/bot{token}"
        self.http = client or httpx.Client(timeout=60)

    def call(self, method: str, **params: Any) -> Any:
        r = self.http.post(f"{self.base}/{method}", json={k: v for k, v in params.items() if v is not None},
                           timeout=params.get("timeout", 20) + 15)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {data.get('description', r.text[:200])}")
        return data["result"]

    def send_voice(self, chat_id: int, path: str) -> None:
        with open(path, "rb") as f:
            r = self.http.post(f"{self.base}/sendVoice", data={"chat_id": chat_id},
                               files={"voice": ("reply.ogg", f, "audio/ogg")}, timeout=60)
        if not r.json().get("ok"):
            raise RuntimeError(f"sendVoice failed: {r.text[:200]}")

    IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")

    def send_file(self, chat_id: int, path: str, caption: str = "") -> str:
        """Images as a photo (seen right in the chat; falls back to a file if Telegram refuses it), others as a file.
        -> "photo" or "file"."""
        p = Path(path)
        size = p.stat().st_size
        if size > 50 * 2**20:
            raise RuntimeError(f"{p.name} is {size / 2**20:.0f} MB; Telegram bots can only send files up to 50 MB")
        if p.suffix.lower() in self.IMAGE_EXT and size <= 10 * 2**20:
            with open(p, "rb") as f:
                r = self.http.post(f"{self.base}/sendPhoto", data={"chat_id": chat_id, "caption": caption[:1000]},
                                   files={"photo": (p.name, f, "image/png" if p.suffix.lower() == ".png" else "image/jpeg")},
                                   timeout=120)
            if r.json().get("ok"):
                return "photo"
        with open(p, "rb") as f:
            r = self.http.post(f"{self.base}/sendDocument", data={"chat_id": chat_id, "caption": caption[:1000]},
                               files={"document": (p.name, f, "application/octet-stream")}, timeout=300)
        if not r.json().get("ok"):
            raise RuntimeError(f"Telegram didn't take the file: {r.text[:200]}")
        return "file"

    def download(self, file_id: str, attempts: int = 3, pause: float = 2.0) -> bytes:
        """The file's bytes. A slow connection gets a few tries with growing waits (one timeout isn't the end)."""
        last: Exception | None = None
        for i in range(max(1, attempts)):
            try:
                path = self.call("getFile", file_id=file_id)["file_path"]
                r = self.http.get(f"{self.file_base}/{path}", timeout=httpx.Timeout(120, connect=20))
                r.raise_for_status()
                return r.content
            except Exception as e:          # timeouts, dropped connections, a 5xx from Telegram
                last = e
                if i + 1 < attempts:
                    time.sleep(pause * (2 ** i))
        raise RuntimeError(f"{type(last).__name__}: {last}" if str(last) else type(last).__name__) from last


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + ([text] if text else [])


class _Pending:
    def __init__(self, chat_id: int, kind: str, options: list[str] | None = None, secret: bool = False):
        self.chat_id, self.kind, self.options = chat_id, kind, options or []
        self.secret = secret              # a password/code: the reply is deleted from the chat and never echoed
        self.event = threading.Event()
        self.result: Any = None


class LiveReply:
    """Tony's answer appearing in Telegram as he writes it (like the user's Jarvis): one message, edited about once a
    second while the text streams in, then set to the finished answer. Telegram limits how often a message may be
    edited, so edits are spaced out; a long answer stops updating near Telegram's size limit and is sent in full,
    split as usual, at the end."""
    EVERY = 1.0          # seconds between edits
    LIMIT = 3900         # Telegram allows 4096 characters per message

    def __init__(self, api, chat_id: int, clock=time.monotonic):
        self.api, self.chat_id, self.clock = api, chat_id, clock
        self.text, self.shown, self.msg_id = "", "", None
        self.full = False
        self._last = -1e9
        self._lock = threading.Lock()

    def __call__(self, chunk: str) -> None:
        with self._lock:
            self.text += chunk or ""
            if self.clock() - self._last >= self.EVERY:
                self._show()

    def _show(self) -> None:
        if self.full:
            return
        now = self.text.strip()
        if len(now) > self.LIMIT:
            now, self.full = now[:self.LIMIT] + " …", True
        if not now or now == self.shown:
            return
        self._last = self.clock()
        try:
            if self.msg_id is None:
                self.msg_id = self.api.call("sendMessage", chat_id=self.chat_id, text=now,
                                            link_preview_options={"is_disabled": True}).get("message_id")
            else:
                self.api.call("editMessageText", chat_id=self.chat_id, message_id=self.msg_id, text=now,
                              link_preview_options={"is_disabled": True})
            self.shown = now
        except Exception:
            log.debug("live reply update failed", exc_info=True)   # (too many edits, a network blip): next one

    def finish(self, answer: str) -> bool:
        """Set the message to the finished answer. -> False when the caller must send it the normal way (nothing was
        shown yet, or it's too long for one message / the last edit failed: the partial message is removed)."""
        with self._lock:
            if self.msg_id is None:
                return False
            final = (answer or "").strip() or "(empty)"
            if len(final) <= self.LIMIT:
                if final == self.shown:
                    return True
                try:
                    self.api.call("editMessageText", chat_id=self.chat_id, message_id=self.msg_id, text=final,
                                  link_preview_options={"is_disabled": True})
                    self.shown = final
                    return True
                except Exception:
                    log.warning("couldn't finish the live reply; sending it as a new message", exc_info=True)
            try:
                self.api.call("deleteMessage", chat_id=self.chat_id, message_id=self.msg_id)
            except Exception:
                pass
            self.msg_id = None
            return False


class TelegramChannel:
    """Confirmations and questions during a Telegram-originated turn, answered with buttons or a reply."""

    def __init__(self, bot: "TelegramBot", chat_id: int):
        self.bot, self.chat_id = bot, chat_id

    def confirm(self, desc: str) -> bool:
        token = self.bot.new_pending(self.chat_id, "confirm")
        self.bot.send(self.chat_id, f"⚠️ {self.bot.name} wants to {desc}\nAllow?",
                      buttons=[[("✅ Yes", f"c:{token}:1"), ("❌ No", f"c:{token}:0")]])
        timer = self._call_if_slow(token, f"{self.bot.name} needs your approval to {desc.splitlines()[0][:150]}. "
                                          "Please open Telegram and answer.")
        try:
            return bool(self.bot.wait(token, default=False))
        finally:
            if timer is not None:
                timer.cancel()

    def confirm_timed(self, desc: str, seconds: float, ring: bool = True) -> bool | None:
        """Like confirm, but waits only `seconds`; None = no answer (the buttons then stop working)."""
        token = self.bot.new_pending(self.chat_id, "confirm")
        self.bot.send(self.chat_id, f"⚠️ {self.bot.name} wants to {desc}\nAllow?",
                      buttons=[[("✅ Yes", f"c:{token}:1"), ("❌ No", f"c:{token}:0")]])
        timer = (self._call_if_slow(token, f"{self.bot.name} needs your approval to {desc.splitlines()[0][:150]}. "
                                           "Please open Telegram and answer.") if ring else None)
        try:
            return self.bot.wait(token, default=None, timeout=seconds)
        finally:
            if timer is not None:
                timer.cancel()

    def _call_if_slow(self, token: str, say: str):
        """If the user hasn't answered after a while, ring them on Telegram (falls back to a loud message)."""
        from jarvis.integrations import phone_call
        cfg = getattr(self.bot.app, "cfg", {}) or {}
        after = phone_call.settings(cfg)["approval_after"]
        if not after or not phone_call.ready(cfg):
            return None
        from jarvis import autonomy
        if autonomy.quiet_now(autonomy.settings(cfg)):      # their quiet hours: a message, but no ringing
            return None

        def go() -> None:
            p = self.bot.pending.get(token)
            if p is None or p.event.is_set():
                return
            phone_call.ring_or_alert(cfg, say, notify=lambda m: self.bot.send(self.chat_id, m),
                                     voice=lambda t: self.bot._voice_reply(self.chat_id, t))
        t = threading.Timer(after, go)
        t.daemon = True
        t.start()
        return t

    def send_file(self, path: str, caption: str = "") -> str:
        self.bot.api.send_file(self.chat_id, path, caption)
        return "Telegram"

    def ask(self, question: str, options: list[str]) -> str | None:
        token = self.bot.new_pending(self.chat_id, "ask", options)
        buttons = [[(o[:40], f"a:{token}:{i}")] for i, o in enumerate(options)] if options else None
        self.bot.send(self.chat_id, f"❓ {question}" + ("\n(tap an option or type your answer)" if options else ""), buttons=buttons)
        timer = self._call_if_slow(token, f"{self.bot.name} is waiting for your answer: {question[:150]}")
        try:
            return self.bot.wait(token, default=None)
        finally:
            if timer is not None:
                timer.cancel()


    def ask_secret(self, question: str, seconds: float = 300) -> str | None:
        """A password or code: typed by the user, handed straight to the tool that asked, and deleted from the chat."""
        token = self.bot.new_pending(self.chat_id, "ask", secret=True)
        self.bot.send(self.chat_id, f"🔐 {question}\n(Type it as a message. I delete your message right away; it goes "
                                    "only to this laptop, never to an AI model or my memory. Voice notes don't work for "
                                    "this.)")
        return self.bot.wait(token, default=None, timeout=seconds)

    def tell(self, text: str) -> None:
        self.bot.send(self.chat_id, text)

    def ask_timed(self, question: str, options: list[str], seconds: float) -> str | None:
        token = self.bot.new_pending(self.chat_id, "ask", options)
        buttons = [[(o[:40], f"a:{token}:{i}")] for i, o in enumerate(options)] if options else None
        self.bot.send(self.chat_id, f"❓ {question}" + ("\n(tap an option or type your answer)" if options else ""),
                      buttons=buttons)
        return self.bot.wait(token, default=None, timeout=seconds)


CURRENT: "TelegramBot | None" = None   # the bot running in this process (one per process), for the telegram_status skill
MAX_WRONG_PER_USER = 5                 # wrong /pair codes before that account is ignored
MAX_WRONG_TOTAL = 20                   # wrong codes overall before a new code is made


def read_state(state_path: str = "~/.jarvis/telegram.json") -> dict:
    try:
        return json.loads(Path(state_path).expanduser().read_text())
    except (OSError, ValueError):
        return {}


# ---- photos the user sends ---------------------------------------------------------------------------------------
LAST_PHOTO_KEY = "telegram:last_photo"
PENDING_PHOTO_KEY = "telegram:photo_pending"
PHOTO_MAX_BYTES = 1_500_000            # plenty for the vision model and a style example; quick on a slow line


def photo_ids(sizes: list[dict]) -> list[str]:
    """file_ids to try, best first: the biggest copy under PHOTO_MAX_BYTES, then the smaller ones, the huge ones last."""
    ok = [s for s in sizes if (s.get("file_size") or 0) <= PHOTO_MAX_BYTES]
    big = [s for s in sizes if (s.get("file_size") or 0) > PHOTO_MAX_BYTES]
    return [s["file_id"] for s in list(reversed(ok)) + big]


def remember_photo(memory, path) -> None:
    import datetime as dt
    try:
        memory.kv_set(LAST_PHOTO_KEY, json.dumps({"path": str(path), "at": dt.datetime.now().isoformat(timespec="seconds")}))
    except Exception:
        log.warning("couldn't remember the photo", exc_info=True)


def last_photo(memory) -> dict:
    try:
        return json.loads(memory.kv_get(LAST_PHOTO_KEY, "") or "{}")
    except (ValueError, AttributeError):
        return {}


def set_pending_photo(memory, ids: list[str], caption: str) -> None:
    try:
        memory.kv_set(PENDING_PHOTO_KEY, json.dumps({"ids": ids, "caption": caption, "at": time.time()}))
    except Exception:
        pass


def pending_photo(memory) -> dict:
    try:
        return json.loads(memory.kv_get(PENDING_PHOTO_KEY, "") or "{}")
    except (ValueError, AttributeError):
        return {}


def clear_pending_photo(memory) -> None:
    try:
        memory.kv_set(PENDING_PHOTO_KEY, "")
    except Exception:
        pass


def fetch_pending_photo(memory) -> Path | None:
    """Try once more to download a photo that didn't come through. -> its saved path, or None."""
    pend = pending_photo(memory)
    bot = CURRENT
    if not pend.get("ids") or bot is None:
        return None
    path = bot._fetch_photo(pend["ids"])
    clear_pending_photo(memory)
    return path



class TelegramBot:
    publish_buttons = True      # blog_draft() sends Publish + share / Skip buttons (the publishing plan uses them)

    def __init__(self, app, api: TelegramAPI, state_path: str = "~/.jarvis/telegram.json",
                 transcriber: Callable[[bytes, str], str] | None = None):
        self.app = app
        self.api = api
        self.state_path = Path(state_path).expanduser()
        from jarvis.config import assistant_name
        self.name = assistant_name(app.cfg)
        self.allowed = {int(x) for x in app.cfg.get("telegram", {}).get("allowed_user_ids", []) or []}
        st = self._load()
        self.paired: set[int] = set(st.get("paired", []))
        # the code stays the same across restarts (Tony restarts himself to update) until it is used
        code = str(st.get("pair_code") or "")
        self.pair_code = code if len(code) == 6 and code.isdigit() else f"{secrets.randbelow(10**6):06d}"
        self._wrong: dict[int, int] = {}
        self._wrong_total = 0
        self.username = ""
        self.last_error = ""
        self.transcriber = transcriber or (lambda audio, name: transcribe(audio, name, app.cfg))
        self.pending: dict[str, _Pending] = {}
        self.jobs: "queue.Queue[tuple[int, Callable[[], None]]]" = queue.Queue()
        self.offset = 0
        self._stop = threading.Event()
        self._warned: set[int] = set()
        self._running = False
        self._threads: list[threading.Thread] = []
        self._start_lock = threading.Lock()
        self._conflicts: list[float] = []   # when getUpdates was cut off by another reader of this bot
        global CURRENT
        CURRENT = self

    # ---- state ---------------------------------------------------------------------------
    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({"paired": sorted(self.paired), "pair_code": self.pair_code,
                                               "pid": os.getpid() if self._running else 0,
                                               "username": self.username}))
        try:
            os.chmod(self.state_path, 0o600)
        except OSError:
            pass

    def authorized(self, user_id: int) -> bool:
        return user_id in self.allowed or user_id in self.paired

    def chats(self) -> list[int]:
        return sorted(self.allowed | self.paired)

    # ---- sending ---------------------------------------------------------------------------
    def send(self, chat_id: int, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> None:
        chunks = split_message(text or "(empty)")
        for i, chunk in enumerate(chunks):
            markup = None
            if buttons and i == len(chunks) - 1:
                markup = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}
            try:
                self.api.call("sendMessage", chat_id=chat_id, text=chunk, reply_markup=markup,
                              link_preview_options={"is_disabled": True})
            except Exception:
                log.exception("telegram send failed")

    def broadcast_file(self, path: str, caption: str = "") -> str | None:
        """A file from a background job, to every chat Tony talks to."""
        sent = 0
        for chat in self.chats():
            try:
                self.api.send_file(chat, path, caption)
                sent += 1
            except Exception:
                log.exception("telegram file send failed")
        return "Telegram" if sent else None

    def broadcast(self, text: str) -> None:
        for chat in self.chats():
            self.send(chat, text)

    # Output protocol for the Runtime
    def notify(self, text: str, alert: bool) -> None:
        self.broadcast(text)

    def blog_draft(self, draft_id: int) -> None:
        from jarvis.memory.personal import personal
        from bs4 import BeautifulSoup

        p = personal(self.app.memory).get_blog_post(draft_id)
        if not p:
            return
        body = BeautifulSoup(p["html"], "html.parser").get_text("\n")
        body = "\n".join(line.strip() for line in body.splitlines() if line.strip())
        text = (f"📰 Blog draft #{draft_id}: {p['title']}\n\n{p['social']}\n\n{body[:2500]}"
                + ("…" if len(body) > 2500 else "")
                + (f"\n\nOriginality: {p['originality']}%" if p.get("originality") is not None else "")
                + (f"\n⚠️ {p['warnings']}" if p["warnings"] else ""))
        for chat in self.chats():
            self.send(chat, text, buttons=[[("✅ Publish + share", f"b:{draft_id}:pub"), ("⏭ Skip", f"b:{draft_id}:skip")]])

    # ---- waiting for the user ----------------------------------------------------------------
    def new_pending(self, chat_id: int, kind: str, options: list[str] | None = None, secret: bool = False) -> str:
        token = secrets.token_hex(4)
        self.pending[token] = _Pending(chat_id, kind, options, secret=secret)
        return token

    def wait(self, token: str, default: Any, timeout: float | None = None) -> Any:
        p = self.pending.get(token)
        if p is None:
            return default
        ok = p.event.wait(WAIT_FOR_USER if timeout is None else timeout)
        self.pending.pop(token, None)
        return p.result if ok else default

    def _pending_ask_for(self, chat_id: int) -> _Pending | None:
        return next((p for p in self.pending.values() if p.chat_id == chat_id and p.kind == "ask" and not p.event.is_set()), None)

    def _pending_confirm_for(self, chat_id: int) -> _Pending | None:
        return next((p for p in self.pending.values() if p.chat_id == chat_id and p.kind == "confirm" and not p.event.is_set()), None)

    def _answer_pending(self, chat_id: int, text: str) -> bool:
        """If a question or an approval is waiting for this chat, answer it with `text`. Returns True if the text was
        used as an answer (so it should not start a new turn). Runs on the poller/voice thread, not the blocked worker."""
        conf = self._pending_confirm_for(chat_id)
        if conf:
            if not self.app.cfg.get("telegram", {}).get("approve_by_text", True):
                self.send(chat_id, "Tap ✅ Yes or ❌ No to approve (text/voice approval is off).")
                return True
            verdict = parse_yes_no(text)
            if verdict is None and len((text or "").split()) >= 3:
                # not a yes/no but an instruction ("make it look professional"): cancel this, then do what they said
                conf.result = False
                conf.event.set()
                self.send(chat_id, "❌ Not done. I'll go with what you just said instead.")
                return False                      # the text starts a new turn, after this one finishes
            if verdict is None:
                self.send(chat_id, "I need a clear yes or no — say 'yes' to allow or 'no' to cancel (or tap the button).")
                return True
            conf.result = verdict
            conf.event.set()
            self.send(chat_id, "✅ Allowed." if verdict else "❌ Cancelled.")
            return True
        ask = self._pending_ask_for(chat_id)
        if ask:
            ask.result = text
            ask.event.set()
            return True
        return False

    # ---- incoming ----------------------------------------------------------------------------
    def handle_update(self, u: dict) -> None:
        if "callback_query" in u:
            return self._handle_callback(u["callback_query"])
        if "edited_message" in u:   # a live location moving: kept up to date quietly; other edits are ignored
            e = u["edited_message"] or {}
            loc = e.get("location") or {}
            if (loc and (e.get("chat") or {}).get("type") == "private"
                    and self.authorized((e.get("from") or {}).get("id"))):
                self._save_location(loc, e.get("edit_date") or e.get("date"))
            return
        msg = u.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        user_id = (msg.get("from") or {}).get("id")
        if chat_id is None or user_id is None or (msg.get("chat") or {}).get("type") != "private":
            return
        text = (msg.get("text") or "").strip()
        if not self.authorized(user_id):
            import re as _re
            m = _re.fullmatch(r"/?pair\b[\s:]*(.*)|([0-9]{3}\s?[0-9]{3})", text, _re.I | _re.S)   # "/pair 123456", "pair 123456", "123456"
            if m:
                if self._wrong.get(user_id, 0) >= MAX_WRONG_PER_USER:
                    return   # too many wrong codes from this account: ignored
                code = (m.group(1) or m.group(2) or "").replace(" ", "")
                if code and secrets.compare_digest(code, self.pair_code):
                    self.paired.add(user_id)
                    self.pair_code = f"{secrets.randbelow(10**6):06d}"   # a used code can't link a second account
                    self._wrong_total = 0
                    self._save()
                    self.send(chat_id, f"✅ Paired. I'm {self.name}, your assistant. Message me any time, or send a voice note.")
                    log.warning("telegram: paired user %s", user_id)
                else:
                    self._wrong[user_id] = self._wrong.get(user_id, 0) + 1
                    self._wrong_total += 1
                    if self._wrong_total >= MAX_WRONG_TOTAL:   # someone is guessing: change the code
                        self.pair_code = f"{secrets.randbelow(10**6):06d}"
                        self._wrong_total = 0
                        self._save()
                    left = MAX_WRONG_PER_USER - self._wrong[user_id]
                    self.send(chat_id, "Wrong pairing code." + (" Send it like this: /pair 123456 (the 6 digits your "
                              f"computer shows; ask {self.name} 'what is my Telegram pairing code?')." if code else
                              " Send /pair followed by the 6-digit code.") + (f" {left} tries left." if left <= 2 else ""))
            elif user_id not in self._warned:
                self._warned.add(user_id)
                self.send(chat_id, "This is a private assistant. If it's yours, send /pair <code> with the code shown on your computer.")
            return
        if msg.get("location") and not msg.get("venue"):   # the user shared where they are (📎 > Location)
            loc, sent = msg["location"], msg.get("date")
            self.jobs.put((chat_id, lambda: self._location_in(chat_id, loc, sent)))
            return
        if not text.startswith("/") and self._stale(chat_id, msg, text):
            return
        waiting = self._pending_ask_for(chat_id)
        if waiting is not None and waiting.secret:          # a password/code is wanted: typed only, then deleted
            if "voice" in msg or "audio" in msg or not text:
                self.send(chat_id, "Please TYPE it as a message (I don't take passwords or codes by voice note).")
                return
            try:
                self.api.call("deleteMessage", chat_id=chat_id, message_id=msg.get("message_id"))
            except Exception:
                log.warning("telegram: couldn't delete a message with a password/code in it")
            waiting.result = text
            waiting.event.set()
            self.send(chat_id, "🔐 Got it (your message is deleted).")
            return
        if "voice" in msg or "audio" in msg:
            f = msg.get("voice") or msg.get("audio")
            # if an approval/question is waiting, the worker thread is blocked on it — transcribe on a side
            # thread and answer there, never via the (blocked) job queue
            if (self._pending_confirm_for(chat_id) or self._pending_ask_for(chat_id)
                    or getattr(self, "_busy_since", 0.0)):     # busy: heard now, and run alongside (or 'stop')
                threading.Thread(target=self._voice_in, args=(chat_id, f["file_id"], True), daemon=True).start()
            else:
                self.jobs.put((chat_id, lambda: self._voice_in(chat_id, f["file_id"], False)))
            return
        doc = msg.get("document") or {}
        if msg.get("photo") or str(doc.get("mime_type", "")).startswith("image/"):
            ids = photo_ids(msg["photo"]) if msg.get("photo") else [doc["file_id"]]
            caption = (msg.get("caption") or "").strip()
            self.jobs.put((chat_id, lambda: self._photo_in(chat_id, ids, caption)))
            return
        if not text:
            self.send(chat_id, "I can read text, voice notes and photos.")
            return
        from jarvis.config import find_secret
        from jarvis.integrations.google_auth import looks_like_redirect
        if (find_secret(text) or __import__("re").search(r"\bEAA[A-Za-z0-9]{40,}", text)
                or looks_like_redirect(text)):   # a key or a one-time Google sign-in code: remove it from the chat
            try:
                self.api.call("deleteMessage", chat_id=chat_id, message_id=msg.get("message_id"))
            except Exception:
                log.warning("telegram: couldn't delete a message containing a key")
            self.jobs.put((chat_id, lambda: self._agent_turn(chat_id, text)))
            return
        # a typed reply answers a waiting approval/question here on the poller thread (the worker is blocked on it)
        if self._answer_pending(chat_id, text):
            return
        if text.startswith("/"):
            return self._command(chat_id, text)
        if self._while_busy(chat_id, text):
            return
        self.jobs.put((chat_id, lambda: self._agent_turn(chat_id, text)))

    def _save_location(self, loc: dict, sent: float | None) -> bool:
        from jarvis import location as whereabouts
        try:
            whereabouts.save_phone(float(loc["latitude"]), float(loc["longitude"]), float(sent or time.time()))
            return True
        except Exception:
            log.exception("telegram: couldn't save a shared location")
            return False

    def _location_in(self, chat_id: int, loc: dict, sent: float | None) -> None:
        """A location sent from the phone: kept for the weather (and 'where am I'), then the weather there."""
        from jarvis import location as whereabouts
        if not self._save_location(loc, sent):
            self.send(chat_id, "I got your location but couldn't save it on the laptop. Try sending it again.")
            return
        lat, lon = float(loc["latitude"]), float(loc["longitude"])
        place = whereabouts.place_name(lat, lon) or f"{lat:.4f}, {lon:.4f}"
        hours = whereabouts.PHONE_FRESH // 3600
        live = " I'll follow it while you share it live." if loc.get("live_period") else ""
        reply = f"📍 Got it: you're in {place}. I'll use this for the weather for the next {hours} hours.{live}"
        try:
            from jarvis.skills import SkillContext
            from jarvis.skills.weather import Weather
            now = Weather(SkillContext(config=self.app.cfg)).run(days=1)
            reply += "\n\n" + "\n".join(ln for ln in now.splitlines() if not ln.startswith("("))
        except Exception as e:  # noqa: BLE001 - the location is saved either way
            reply += f"\n\n(I couldn't get the weather there just now: {str(e)[:120]})"
        self.send(chat_id, reply)

    def _stale(self, chat_id: int, msg: dict, text: str) -> bool:
        """A message that reaches Tony long after it was sent (the laptop was off or asleep, Tony wasn't running):
        Telegram keeps it and hands it over when he's back. Doing 'play music' or 'open YouTube' hours later is
        wrong, so he asks first; no answer = he leaves it. A plain question is just answered. -> True if handled."""
        import datetime as _dt
        mins = float(((self.app.cfg.get("telegram") or {}).get("stale_minutes", 30)) or 0)
        sent = float(msg.get("date") or 0)
        if not mins or not sent or msg.get("_fresh") or time.time() - sent < mins * 60:
            return False
        if text.endswith("?") and not self._pending_confirm_for(chat_id):
            return False
        what = (f"“{text[:200]}”" if text else "a voice note" if ("voice" in msg or "audio" in msg)
                else "a photo" if (msg.get("photo") or msg.get("document")) else "a message")
        when = _dt.datetime.fromtimestamp(sent)
        day = "" if when.date() == _dt.date.today() else (" yesterday" if (_dt.date.today() - when.date()).days == 1
                                                          else f" on {when:%d %b}")
        token = self.new_pending(chat_id, "confirm")
        self.send(chat_id, f"⏰ You sent me {what} at {when:%H:%M}{day}, but I only received it now (I was offline or "
                           "the laptop was asleep). Do you still want me to do it now?",
                  buttons=[[("✅ Yes, do it now", f"c:{token}:1"), ("❌ No, leave it", f"c:{token}:0")]])

        def answer() -> None:
            if self.wait(token, default=False):
                again = dict(msg, _fresh=True)
                self.handle_update({"message": again})
            else:
                self.send(chat_id, "Okay, I've left it.")
        threading.Thread(target=answer, daemon=True, name="telegram-stale").start()
        return True

    STOP = __import__("re").compile(r"^\W*(stop|cancel|abort|halt|wait,? stop|stop (it|that|now|what you'?re doing)|"
                                    r"never ?mind)\W*$", __import__("re").I)

    def _while_busy(self, chat_id: int, text: str) -> bool:
        """A message while Tony is still working on the last one: 'stop' stops it; anything else runs ALONGSIDE it
        as a task of its own (instead of waiting in the queue). -> True if handled here."""
        since = getattr(self, "_busy_since", 0.0)
        if not since or time.time() - since < 3:
            return False
        if self.STOP.match(text):
            self.app.agent.stop_flag.set()
            self.send(chat_id, "⏹ Stopping what I'm doing after the step I'm on.")
            return True
        if not ((self.app.cfg.get("tasks") or {}).get("while_busy", True)):
            return False
        from jarvis import jobs
        job = jobs.for_app(self.app).start(text, origin=TelegramChannel(self, chat_id))
        self.send(chat_id, f"🧵 I'm still busy with your last request, so I've started this one alongside it "
                           f"(task {job.id}). I'll message you when it's done.")
        return True

    def _handle_callback(self, cq: dict) -> None:
        user_id = (cq.get("from") or {}).get("id")
        data = cq.get("data", "")
        try:
            self.api.call("answerCallbackQuery", callback_query_id=cq["id"])
        except Exception:
            pass
        if not self.authorized(user_id):
            return
        chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id", user_id)
        msg_id = (cq.get("message") or {}).get("message_id")
        kind, _, rest = data.partition(":")
        if kind in ("c", "a"):
            token, _, val = rest.partition(":")
            p = self.pending.get(token)
            if not p or p.event.is_set():
                return
            if kind == "c":
                p.result = val == "1"
                label = "✅ Allowed" if p.result else "❌ Declined"
            else:
                p.result = p.options[int(val)] if val.isdigit() and int(val) < len(p.options) else None
                label = f"→ {p.result}"
            p.event.set()
            self._close_buttons(chat_id, msg_id, label)
        elif kind == "b":
            pid, _, action = rest.partition(":")
            if action == "pub":
                self._close_buttons(chat_id, msg_id, "⏳ Publishing…")
                self.jobs.put((chat_id, lambda: self._publish(chat_id, int(pid))))
            else:
                try:
                    from jarvis import publish_plan
                    publish_plan.note_skipped(self.app.memory, int(pid))   # the plan won't offer it again
                except Exception:
                    pass
                self._close_buttons(chat_id, msg_id, "⏭ Skipped (still saved as a draft)")

    def _close_buttons(self, chat_id: int, msg_id: int | None, label: str) -> None:
        if msg_id is None:
            return
        try:
            self.api.call("editMessageReplyMarkup", chat_id=chat_id, message_id=msg_id, reply_markup={"inline_keyboard": []})
        except Exception:
            pass
        self.send(chat_id, label)

    def _command(self, chat_id: int, text: str) -> None:
        from jarvis.skills.base import SkillContext
        from jarvis.skills.planning_skills import ShowDayPlan
        from jarvis.skills.schedule_skills import ListDeadlines, ListSchedule

        cmd = text.split()[0].lower().split("@")[0]
        ctx = SkillContext(config=self.app.cfg, memory=self.app.memory)
        if cmd in ("/start", "/help"):
            self.send(chat_id, "Talk to me normally, by text or voice note.\n/plan today's plan\n/schedule this week\n"
                               "/deadlines upcoming deadlines\n/reset start a fresh conversation")
        elif cmd == "/plan":
            self.send(chat_id, ShowDayPlan(ctx).run())
        elif cmd == "/schedule":
            self.send(chat_id, ListSchedule(ctx).run(range="next_7_days"))
        elif cmd == "/deadlines":
            self.send(chat_id, ListDeadlines(ctx).run())
        elif cmd == "/reset":
            with self.app.lock:
                self.app.agent.reset()
            self.send(chat_id, "Fresh conversation started. I still remember your facts, schedule and tasks.")
        else:
            self.jobs.put((chat_id, lambda: self._agent_turn(chat_id, text)))

    # ---- work (runs on the worker thread, one at a time) -----------------------------------
    def _agent_turn(self, chat_id: int, text: str, speak_reply: bool = False) -> None:
        from jarvis.llm.router import AllProvidersFailed

        channels.use(TelegramChannel(self, chat_id))
        try:
            self.api.call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:
            pass
        status = {"id": None, "text": "", "done": False}
        who = str((self.app.cfg.get("user") or {}).get("address_as") or "").strip()
        lock = threading.Lock()

        def show(step: str) -> None:   # one "on it" message, edited as he moves from step to step
            with lock:
                if status["done"]:
                    return
                line = f"⏳ On it{', ' + who if who else ''}: {step}…"
                if line == status["text"]:
                    return
                status["text"] = line
                try:
                    if status["id"] is None:
                        status["id"] = self.api.call("sendMessage", chat_id=chat_id, text=line).get("message_id")
                    else:
                        self.api.call("editMessageText", chat_id=chat_id, message_id=status["id"], text=line)
                except Exception:
                    pass

        live = LiveReply(self.api, chat_id) if (self.app.cfg.get("telegram") or {}).get("stream_replies", True) else None
        slow = threading.Timer(6, lambda: show("thinking"))   # no step yet after a few seconds: say he's on it anyway
        slow.daemon = True
        slow.start()
        try:
            with self.app.lock:
                self._busy_since = time.time()
                try:
                    answer = self.app.agent.run(text, progress=show, stream=live)
                finally:
                    self._busy_since = 0.0
        except AllProvidersFailed as e:
            from jarvis.llm.router import friendly
            answer = friendly(e)
        except Exception as e:
            log.exception("telegram turn failed")
            answer = f"Something went wrong: {type(e).__name__}: {e}"
        slow.cancel()
        with lock:
            status["done"] = True
            if status["id"] is not None:   # the work is done: the progress line has served its purpose
                try:
                    self.api.call("deleteMessage", chat_id=chat_id, message_id=status["id"])
                except Exception:
                    pass
        if live is None or not live.finish(answer):
            self.send(chat_id, answer)
        if speak_reply and self.app.cfg.get("telegram", {}).get("voice_replies"):
            self._voice_reply(chat_id, answer)

    def _voice_reply(self, chat_id: int, text: str) -> None:
        """Send a spoken version of the answer back as a Telegram voice note (needs ffmpeg + an OS voice)."""
        import os
        import tempfile

        from jarvis.speech_out import to_voice_ogg

        engine = self.app.cfg.get("voice", {}).get("engine", "auto")
        path = tempfile.NamedTemporaryFile(suffix=".ogg", delete=False).name
        try:
            if to_voice_ogg(text, path, engine=engine, voice=self.app.cfg.get("voice", {}), name=self.name):
                self.api.send_voice(chat_id, path)
        except Exception:
            log.warning("voice reply failed", exc_info=True)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _voice_in(self, chat_id: int, file_id: str, answering: bool) -> None:
        try:
            audio = self.api.download(file_id)
            text = self.transcriber(audio, "voice.ogg")
        except (TranscriptionError, Exception) as e:
            self.send(chat_id, f"I couldn't understand that voice note: {e}")
            return
        self.send(chat_id, f"🎙 “{text}”")
        if self._answer_pending(chat_id, text):
            return
        if answering and self._while_busy(chat_id, text):
            return
        if answering:   # the pending prompt vanished (timed out / answered elsewhere); treat it as a new turn
            self.jobs.put((chat_id, lambda: self._agent_turn(chat_id, text, speak_reply=True)))
        else:
            self._agent_turn(chat_id, text, speak_reply=True)

    PHOTO_RETRIES = (15, 60, 180)       # seconds: when to try a failed photo download again, in the background

    def _photo_in(self, chat_id: int, file_ids: list[str] | str, caption: str, retry: int = 0) -> None:
        """A photo from the user: saved to Pictures/Tony Telegram, then handled with its caption as a normal message
        (e.g. "make my coloring books like this" uses it as the style example). If it won't download, Tony says so,
        notes it in the conversation (so "can you see my picture?" makes sense to him) and keeps trying."""
        ids = [file_ids] if isinstance(file_ids, str) else list(file_ids)
        try:
            path = self._fetch_photo(ids)
        except Exception as e:
            self._photo_failed(chat_id, ids, caption, retry, e)
            return
        clear_pending_photo(self._mem())
        note = f"[The user sent a photo on Telegram, saved at {path}]"
        self._agent_turn(chat_id, f"{note} {caption}" if caption else f"{note} (no caption: ask what to do with it)")

    def _mem(self):
        return getattr(getattr(self, "app", None), "memory", None)

    def _fetch_photo(self, ids: list[str]) -> Path:
        import datetime as dt
        last: Exception | None = None
        for fid in ids:                     # a smaller copy of the same photo if the first won't come through
            try:
                data = self.api.download(fid)
                break
            except Exception as e:
                last = e
        else:
            raise last or RuntimeError("no photo")
        folder = Path.home() / "Pictures" / "Tony Telegram"
        folder.mkdir(parents=True, exist_ok=True)
        ext = ".png" if data[:4] == b"\x89PNG" else ".jpg"
        path = folder / f"photo-{dt.datetime.now():%Y%m%d-%H%M%S}{ext}"
        path.write_bytes(data)
        remember_photo(self._mem(), path)
        return path

    def _photo_failed(self, chat_id: int, ids: list[str], caption: str, retry: int, err: Exception) -> None:
        set_pending_photo(self._mem(), ids, caption)
        later = self.PHOTO_RETRIES[retry] if retry < len(self.PHOTO_RETRIES) else None
        said = f" (your message with it: “{caption}”)" if caption else ""
        if later is not None:
            msg = (f"Your photo didn't come through yet{said}: the download from Telegram timed out ({err}). I'll try "
                   f"again in {later if later < 60 else later // 60} {'seconds' if later < 60 else 'minute(s)'} "
                   "and carry on with it when it arrives.")
            t = threading.Timer(later, lambda: self.jobs.put((chat_id, lambda: self._photo_in(chat_id, ids, caption,
                                                                                             retry + 1))))
            t.daemon = True
            t.start()
        else:
            msg = (f"I still couldn't download your photo{said} from Telegram ({err}). Please send it again, or as a "
                   "file (📎 → File), which often gets through a slow connection better.")
        if retry == 0 or later is None:     # don't repeat the same message at every quiet retry
            self.send(chat_id, msg)
            try:
                self.app.agent.inject_assistant(msg)   # so he knows about the photo when the user asks after it
            except Exception:
                pass

    def _publish(self, chat_id: int, draft_id: int) -> None:
        from jarvis.skills.base import SkillContext, SkillError
        from jarvis.skills.blog import BlogPublish

        try:  # the button press is the approval
            out = BlogPublish(SkillContext(config=self.app.cfg, memory=self.app.memory, router=self.app.router)).run(draft_id=draft_id)
        except SkillError as e:
            out = f"Not published: {e}"
        from jarvis.skills.base import take_reports
        self.send(chat_id, take_reports(out)[0])

    # ---- loops -------------------------------------------------------------------------------
    def poll_once(self, timeout: int = 30) -> int:
        updates = self.api.call("getUpdates", offset=self.offset or None, timeout=timeout,
                                allowed_updates=["message", "edited_message", "callback_query"])
        for u in updates:
            self.offset = max(self.offset, u["update_id"] + 1)
            try:
                self.handle_update(u)
            except Exception:
                log.exception("telegram update failed")
        return len(updates)

    def work_once(self, timeout: float = 1.0) -> bool:
        try:
            _, job = self.jobs.get(timeout=timeout)
        except queue.Empty:
            return False
        try:
            job()
        except Exception:      # one failing job must never stop the worker (Tony would go silent on Telegram)
            log.exception("telegram job failed")
        finally:
            self.jobs.task_done()
        return True

    def status(self) -> dict:
        """For the telegram_status skill: is the bot reachable, its @username, the pairing code, who is linked."""
        if not self.username:
            try:
                self.username = self.api.call("getMe").get("username", "")
                self.last_error = ""
            except Exception as e:
                self.last_error = str(e)
        return {"running": self._running, "username": self.username, "pair_code": self.pair_code,
                "paired": len(self.chats()), "error": self.last_error}

    CONFLICT_WINDOW = 600     # seconds: several cut-offs within this = something else really reads this bot
    CONFLICTS_TO_REPORT = 4

    def start(self) -> None:
        """Start listening. Safe to call again: while it's already listening nothing more starts (two listeners on
        one bot cut each other off: "Conflict: terminated by other getUpdates request")."""
        with self._start_lock:
            if any(t.is_alive() for t in self._threads):
                self._running = True
                return
            other = other_owner(self.state_path)
            if other:   # another Tony on this computer already listens: two would cut each other off
                self.last_error = f"Telegram is handled by Tony's other window (process {other}) on this computer"
                log.warning("telegram: not listening here: %s", self.last_error)
                return
            self._stop.clear()
            self._running = True
            try:
                self.status()
                self._save()   # other Tony windows can read the code and see this one owns the bot
            except Exception:
                pass
            self._threads = [threading.Thread(target=self._poller, daemon=True, name="telegram-poll"),
                             threading.Thread(target=self._worker, daemon=True, name="telegram-worker")]
            for t in self._threads:
                t.start()

    def _poller(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            try:
                self.poll_once()
                backoff = 1
                if not self._conflicting():
                    self.last_error = ""
            except Exception as e:
                if "terminated by other getupdates" in str(e).lower() or "conflict" in str(e).lower():
                    self._conflict(str(e))
                    self._stop.wait(2)     # usually a moment's overlap (a restart): just carry on
                    continue
                self.last_error = str(e)
                log.warning("telegram polling error: %s (retrying in %ss)", e, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _worker(self) -> None:
        while not self._stop.is_set():
            self.work_once()

    def _conflicting(self) -> bool:
        now = time.time()
        self._conflicts = [t for t in self._conflicts if now - t < self.CONFLICT_WINDOW]
        return len(self._conflicts) >= self.CONFLICTS_TO_REPORT

    def _conflict(self, err: str) -> None:
        """Another program asked Telegram for this bot's messages. Once is a restart overlapping; again and again means
        something else really reads them (and may get messages meant for me): say what it is and what fixes it."""
        self._conflicts.append(time.time())
        log.info("telegram: %s", err)
        if not self._conflicting():
            return
        other = other_owner(self.state_path)
        if other:
            self.last_error = (f"Tony's other window (process {other}) on this computer is also reading my Telegram "
                               "messages; close that window")
        else:
            self.last_error = ("another program is reading my Telegram messages with the same bot token (Tony on "
                               "another computer, or an old copy), so some messages may go to it instead of me. If you "
                               "don't know what it is, get a new token: in Telegram open @BotFather, send /revoke, pick "
                               "your bot, and paste the new token to me")
        log.warning("telegram: %s", self.last_error)

    def stop(self) -> None:
        self._stop.set()
        self._running = False
        try:
            self._save()
        except Exception:
            pass


def other_owner(state_path: str | Path = "~/.jarvis/telegram.json") -> int:
    """The process id of another Tony on this computer that is listening to the bot, or 0."""
    try:
        pid = int(read_state(str(state_path)).get("pid") or 0)
    except (TypeError, ValueError):
        return 0
    if not pid or pid == os.getpid():
        return 0
    try:
        import psutil
        proc = psutil.Process(pid)
        cmd = " ".join(proc.cmdline()).lower()
    except Exception:   # gone (or not ours to look at): nobody else is listening
        return 0
    return pid if "jarvis" in cmd and "python" in cmd else 0


def from_env(app, **kw) -> TelegramBot:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather and export its token.")
    return TelegramBot(app, TelegramAPI(token), **kw)


def run_service(app) -> int:
    """`jarvis telegram`: headless Jarvis reachable from your phone."""
    from jarvis.runtime import Runtime

    bot = from_env(app)
    print(f"{bot.name} on Telegram is running. Pairing code: {bot.pair_code}  (send '/pair {bot.pair_code}' to your bot)")
    if bot.chats():
        print(f"Already paired with {len(bot.chats())} account(s).")
    rt = Runtime(app, [bot])
    from jarvis.app import warm_up
    warm_up(app)
    rt.start()
    bot.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        bot.stop()
        rt.stop()
        from jarvis.app import close_browser
        close_browser(app)
        app.agent.end_current_session()
        app.agent.wait_background(timeout=30)
    return 0
