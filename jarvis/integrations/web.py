"""A local web dashboard for Tony: chat in the browser and see tasks, schedule, deadlines, memory and reminders.

Dependency-free (Python's http.server). Bound to localhost by default — it has no authentication, so it must not
be exposed to a network. Chat runs on a worker thread; approval prompts from risky tools surface to the browser as
a dialog (the same pending/respond pattern as the Telegram bot) and the agent waits for the click.

Hands-free: with the HUD page open in Edge/Chrome, saying "Hey Tony" (or just "Tony, ...") needs no key: he answers "Yes, Sir?",
listens until you stop talking and replies aloud. On by default (dashboard.hands_free); the page keeps its own on/off choice.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jarvis import channels

log = logging.getLogger(__name__)


def _version() -> str:
    """The code version this process loaded (git commit), so the page can refresh itself after an update."""
    try:
        from jarvis.updater import head, repo_root
        root = repo_root()
        return head(root)[:12] if root else ""
    except Exception:
        return ""


VERSION = _version()
PAGES = {"clean": Path(__file__).with_name("dashboard.html"), "hud": Path(__file__).with_name("dashboard_hud.html")}
STATIC_DIR = Path(__file__).with_name("static")
STATIC_TYPES = {".mp3": "audio/mpeg", ".md": "text/plain; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}
RESPONSE_WAIT = 300  # seconds to wait for the user to answer an approval dialog


class Turn:
    def __init__(self, message: str):
        self.id = uuid.uuid4().hex[:12]
        self.message = message
        self.status = "running"          # running | awaiting | done | error
        self.answer = ""
        self.pending: dict | None = None  # {kind: confirm|ask, text, options}
        self.event = threading.Event()
        self.response = None
        self.files: list[dict] = []      # files Tony handed the user in this reply (screenshots, documents)
        self.partial = ""                # the reply so far, as Tony writes it (the page shows and speaks it live)


# Files handed to the browser, by random id. Only these are ever served, never an arbitrary path.
SHARED: dict[str, str] = {}
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")


class WebChannel:
    """Routes a turn's confirmations/questions to the browser and blocks until it answers."""

    def __init__(self, turn: Turn):
        self.turn = turn

    def _await(self, pending: dict, timeout: float | None = None):
        self.turn.response = None
        self.turn.pending = pending
        self.turn.status = "awaiting"
        self.turn.event.clear()
        got = self.turn.event.wait(RESPONSE_WAIT if timeout is None else timeout)
        self.turn.pending = None
        self.turn.status = "running"
        return self.turn.response if got else None

    def confirm(self, desc: str) -> bool:
        return self._await({"kind": "confirm", "text": desc}) is True

    def confirm_timed(self, desc: str, seconds: float, ring: bool = True) -> bool | None:
        got = self._await({"kind": "confirm", "text": desc}, timeout=seconds)
        return None if got is None else got is True

    def send_file(self, path: str, caption: str = "") -> str:
        token = uuid.uuid4().hex
        SHARED[token] = str(path)
        while len(SHARED) > 100:                           # keep the most recent only
            SHARED.pop(next(iter(SHARED)))
        name = Path(path).name
        self.turn.files.append({"name": name, "url": f"/api/file?id={token}", "caption": caption,
                                "image": name.lower().endswith(IMAGE_EXT)})
        return "the dashboard"

    def ask(self, question: str, options: list[str]) -> str | None:
        return self._await({"kind": "ask", "text": question, "options": options})

    def ask_timed(self, question: str, options: list[str], seconds: float) -> str | None:
        return self._await({"kind": "ask", "text": question, "options": options}, timeout=seconds)

    def ask_secret(self, question: str, seconds: float = 300) -> str | None:
        """A password or code: the page shows a password box; the answer goes only to the tool that asked."""
        got = self._await({"kind": "ask", "text": question, "options": [], "secret": True}, timeout=seconds)
        self.turn.response = None                          # not left lying on the turn
        return got if isinstance(got, str) else None


class WebOutput:
    """Messages Tony starts himself (morning brief, reminders, deadline warnings, blog drafts), kept for the browser
    to pick up. The page shows each new one and reads `speech` (a shorter version, if given) aloud."""
    accepts_speech = True

    def __init__(self):
        from collections import deque
        self.boot = uuid.uuid4().hex[:8]  # lets the page tell a fresh Tony (ids restart) from one it already read
        self.messages: deque = deque(maxlen=40)
        self._n = 0
        self._lock = threading.Lock()

    def notify(self, text: str, alert: bool, speech: str | None = None, silent: bool = False) -> None:
        """silent: show it but don't read it aloud in the browser (he already said it, through the speakers)."""
        import datetime as dt
        with self._lock:
            self._n += 1
            self.messages.append({"id": self._n, "text": text, "speech": "" if silent else (speech or text), "alert": bool(alert),
                                  "ts": dt.datetime.now().strftime("%H:%M")})

    def blog_draft(self, draft_id: int) -> None:
        self.notify(f"📰 Blog draft #{draft_id} is ready. Review it, then say 'publish draft {draft_id}'.", False)

    def recent(self) -> dict:
        with self._lock:
            return {"boot": self.boot, "messages": list(self.messages)}


class Dashboard:
    def __init__(self, app):
        self.app = app
        self.inbox = WebOutput()
        self.turns: dict[str, Turn] = {}
        self._lock = threading.Lock()
        from collections import deque
        self.log: deque = deque(maxlen=24)   # recent activity for the HUD log feed
        prev = app.agent.on_event

        def hook(kind, d):
            self._record(kind, d)
            prev(kind, d)

        app.agent.on_event = hook

    def _record(self, kind: str, d: dict) -> None:
        import datetime as dt

        ts = dt.datetime.now().strftime("%H:%M:%S")
        line = None
        if kind == "tool_start":
            line = d.get("desc") or d.get("tool")
        elif kind == "tool_end" and not d.get("ok", True):
            line = f"error: {str(d.get('preview', ''))[:60]}"
        elif kind == "denied":
            line = f"declined: {d.get('tool')}"
        elif kind == "learned":
            line = f"learned: {d.get('fact', '')[:60]}"
        elif kind == "scheduled":
            line = f"noted: {d.get('title', '')}"
        elif kind == "timing":
            line = (f"reply {d.get('total', 0):.1f}s · model {d.get('llm', 0):.1f}s x{d.get('llm_calls', 0)}"
                    f" · tools {d.get('tools', 0):.1f}s · prep {d.get('prep', 0):.1f}s")
            print(f"[{ts}] {line}  ({d.get('model', '')})", flush=True)
        if line:
            self.log.appendleft({"ts": ts, "text": str(line)[:90]})

    def system(self) -> dict | None:
        try:
            import psutil

            vm = psutil.virtual_memory()
            du = psutil.disk_usage("/")
            return {
                "cpu": round(psutil.cpu_percent(interval=0.0)),
                "mem_pct": round(vm.percent), "mem_used": round(vm.used / 2**30, 1), "mem_total": round(vm.total / 2**30, 1),
                "disk_pct": round(du.percent), "disk_free": round(du.free / 2**30), "disk_total": round(du.total / 2**30),
            }
        except Exception:
            return None

    # ---- data the dashboard shows ------------------------------------------------
    def idle(self) -> bool:
        """No conversation turn in progress or waiting for your answer (safe moment to restart)."""
        with self._lock:
            return not any(t.status in ("running", "awaiting") for t in self.turns.values())

    def state(self) -> dict:
        from jarvis.config import assistant_name
        from jarvis.memory.personal import personal
        from jarvis.memory.schedule import schedule
        from jarvis.skills.schedule_skills import ListDeadlines, ListSchedule
        from jarvis.skills.base import SkillContext

        app = self.app
        pd = personal(app.memory)
        ctx = SkillContext(config=app.cfg, memory=app.memory)
        tasks = [{"id": t["id"], "title": t["title"], "due": t["due"], "priority": t["priority"], "project": t["project"]}
                 for t in pd.list_tasks("open")[:40]]
        sched = schedule(app.memory)
        import datetime as dt
        now = dt.datetime.now().astimezone()
        agenda = [{"title": o["title"], "kind": o["kind"], "start": o["occ_start"].isoformat(timespec="minutes"),
                   "all_day": bool(o["all_day"])}
                  for o in sched.agenda(now, now + dt.timedelta(days=7))[:30]]
        facts = [{"id": f["id"], "text": f["text"]} for f in app.memory.list_facts()[:60]]
        reminders = [{"id": r["id"], "text": r["text"], "due": r["due"].isoformat(timespec="minutes")}
                     for r in app.memory.pending_reminders()[:20]]
        return {
            "name": assistant_name(app.cfg),
            "version": VERSION,
            "approval": app.agent.approval.mode,
            "model": (app.router.describe().get("chat") or ["(none)"])[0],
            "offline": app.router.mode == "offline" if hasattr(app.router, "mode") else False,
            "skills": len(app.registry.skills),
            "tasks": tasks, "schedule": agenda, "deadlines_text": ListDeadlines(ctx).run(days=30),
            "facts": facts, "reminders": reminders,
            "system": self.system(), "log": list(self.log),
            "providers": self._providers(), "capabilities": self._capabilities(),
            "voice": self._voice(),
            "inbox": self.inbox.recent(),
            "boot": self._boot(),
            "hands_free": self._hands_free(),
            "ears": self.ears_status(),
        }

    def ears_status(self) -> dict:
        """Can Tony hear his name through the microphone by himself (no browser)? See jarvis/ears.py."""
        e = getattr(self.app, "ears", None)
        return e.status() if e is not None else {"active": False, "state": "off", "note": "", "muted": False}

    def _hands_free(self) -> dict:
        """Saying "Hey Tony" (or just his name) from across the room: ON unless dashboard.hands_free is false or
        you switched it off on the page yourself. address is how he answers ("Yes, Sir?")."""
        cfg = self.app.cfg
        return {"default": bool((cfg.get("dashboard", {}) or {}).get("hands_free", True)),
                "address": str((cfg.get("user") or {}).get("address_as") or "").strip()}

    def _boot(self) -> dict:
        b = (self.app.cfg.get("dashboard", {}) or {}).get("boot", {}) or {}
        return {"enabled": bool(b.get("enabled", True)), "full": str(b.get("full", "always")),
                "music": bool(b.get("music", True)), "clap": bool(b.get("clap", True)),
                "claps": 2 if int(b.get("claps", 1) or 1) >= 2 else 1,
                "wake_words": list(b.get("wake_words") or ["tony", "hey tony", "wake up"]),
                "sound": "voice" if str(b.get("sound", "original")).lower() == "voice" else "original",
                "intro": str(b.get("intro", "{greeting}. Allow me to introduce myself. I am {name}, your virtual "
                                           "artificial intelligence. All systems are online.") or "")}

    def _voice(self) -> dict:
        v = self.app.cfg.get("voice", {}) or {}
        return {"voices": list(v.get("browser_voices") or []), "pitch": float(v.get("pitch", 1.0) or 1.0),
                "rate": float(v.get("rate", 1.0) or 1.0)}

    def _providers(self) -> list[dict]:
        """Which LLM providers are configured (online = a client exists in some chain / key is set)."""
        r = self.app.router
        labels: set[str] = set()
        for chains in list(getattr(r, "_modes", {}).values()) + [getattr(r, "chains", {})]:
            for chain in chains.values():
                for b in chain:
                    labels.add(b.label.split("/", 1)[0])
        return [{"name": p, "online": p in labels} for p in ("groq", "gemini", "openrouter", "ollama")]

    def _capabilities(self) -> list[dict]:
        import os

        cfg = self.app.cfg
        has = lambda name: name in self.app.registry.skills
        return [
            {"name": "web search", "on": has("web_search")},
            {"name": "google calendar", "on": bool(cfg.get("calendar", {}).get("ics_sources") or os.environ.get("JARVIS_ICS_URLS"))},
            {"name": "email", "on": bool(cfg.get("email", {}).get("address"))},
            {"name": "files", "on": has("read_file")},
            {"name": "browser", "on": has("browse_web") and cfg.get("browser", {}).get("enabled", True)},
        ]

    # ---- chat turns --------------------------------------------------------------
    def start_turn(self, message: str) -> str:
        turn = Turn(message)
        with self._lock:
            self.turns[turn.id] = turn
            # keep only the most recent handful
            for old in list(self.turns)[:-8]:
                self.turns.pop(old, None)
        threading.Thread(target=self._run, args=(turn,), daemon=True).start()
        return turn.id

    def _run(self, turn: Turn) -> None:
        from jarvis.llm.router import AllProvidersFailed

        channels.use(WebChannel(turn))
        import time as _t
        t0 = _t.monotonic()
        try:
            with self.app.lock:
                live = None
                if ((getattr(self.app, "cfg", None) or {}).get("dashboard") or {}).get("stream_replies", True):
                    def live(chunk: str) -> None:            # the page shows it as it's written, and speaks
                        turn.partial = turn.partial + (chunk or "")   # each finished sentence straight away
                turn.answer = self.app.agent.run(turn.message, progress=lambda m: setattr(turn, "progress", m),
                                                 **({"stream": live} if live else {}))
            turn.took = round(_t.monotonic() - t0, 1)
            role = getattr(self.app.agent, "last_role", "chat")
            tm = (list(getattr(self.app.agent, "timings", [])) or [{}])[-1]
            turn.parts = (f"AI {tm.get('llm', 0)}s · tools {tm.get('tools', 0)}s · prep {tm.get('prep', 0)}s") if tm else ""
            turn.model = str(getattr(self.app.router, "last_used", {}).get(role, "")) + (" · thinking hard" if role == "reasoning" else "")
            turn.status = "done"
        except AllProvidersFailed as e:
            from jarvis.llm.router import friendly
            turn.answer = friendly(e)
            turn.status = "error"
        except Exception as e:  # pragma: no cover - defensive
            log.exception("web turn failed")
            turn.answer = f"Something went wrong: {type(e).__name__}: {e}"
            turn.status = "error"

    def turn_state(self, turn_id: str) -> dict | None:
        t = self.turns.get(turn_id)
        if not t:
            return None
        return {"status": t.status, "answer": t.answer, "pending": t.pending, "progress": getattr(t, "progress", ""),
                "partial": getattr(t, "partial", "") if t.status in ("running", "awaiting") else "",
                "files": getattr(t, "files", []),
                "took": getattr(t, "took", None), "model": getattr(t, "model", ""), "parts": getattr(t, "parts", "")}

    def respond(self, turn_id: str, value) -> bool:
        t = self.turns.get(turn_id)
        if not t or t.status != "awaiting":
            return False
        t.response = value
        t.event.set()
        return True


def _local_host(value: str, port: int) -> bool:
    """Is this Host value (name[:port]) this machine's dashboard? A DNS-rebinding page always arrives with
    its own domain name here, so only 'localhost' or a bare IP address, on Tony's port, is accepted."""
    import ipaddress
    v = (value or "").strip().lower()
    if v.startswith("["):   # [::1]:8765
        end = v.find("]")
        if end < 0:
            return False
        name, rest = v[1:end], v[end + 1:]
        if rest and not rest.startswith(":"):
            return False
        p = rest[1:]
    else:
        name, _, p = v.partition(":")
    if p:
        if not p.isdigit() or int(p) != port:
            return False
    elif port != 80:
        return False
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _foreign(headers, port: int, path: str) -> str:
    """Why this request isn't from Tony's own page ('' = it's fine)."""
    host = (headers.get("Host") or "").strip()
    if host and not _local_host(host, port):
        return f"Host {host!r}"
    origin = (headers.get("Origin") or "").strip()
    if origin:
        if not origin.lower().startswith("http://"):
            return f"Origin {origin!r}"
        netloc = origin[len("http://"):].rstrip("/").lower()
        if (host and netloc != host.lower()) or not _local_host(netloc, port):
            return f"Origin {origin!r}"
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    page = path == "/" or path.startswith("/?") or path == "/favicon.ico"
    if site in ("cross-site", "same-site") and not (page and headers.get("Sec-Fetch-Mode", "navigate") == "navigate"):
        return f"Sec-Fetch-Site {site}"   # a link elsewhere may still open the page itself, nothing more
    return ""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    @property
    def dash(self) -> Dashboard:
        return self.server.dashboard  # type: ignore[attr-defined]

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _refuse(self) -> bool:
        """Turn away requests that don't come from Tony's own page. Any website open in the browser can
        send a blind POST to 127.0.0.1 (a text/plain one needs no CORS check), and a DNS-rebinding page
        can read the answers. So: the Host must be this machine and port, a browser's Origin must be this
        page, and the browser must not say the request is cross-site. Tools that send neither header
        (curl, Tony's own already_running check) still work."""
        why = _foreign(self.headers, self.server.server_address[1], self.path)
        if why:
            log.warning("dashboard: refused %s %s (%s)", self.command, self.path.split("?", 1)[0], why)
            self._json({"error": "this request didn't come from Tony's own page"}, 403)
            return True
        return False

    def do_GET(self):
        if self._refuse():
            return
        if self.path == "/" or self.path.startswith("/?"):
            theme = "clean"
            if "theme=hud" in self.path:
                theme = "hud"
            elif "theme=clean" not in self.path:
                theme = (self.dash.app.cfg.get("dashboard", {}).get("theme") or "clean")
            page = PAGES.get(theme, PAGES["clean"])
            try:
                html = page.read_text(encoding="utf-8")
            except OSError:
                html = "<h1>dashboard page missing</h1>"
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if self.path == "/favicon.ico":       # browsers ask for it on every load: answer instead of logging a 404
            return self._send(204, b"", "image/x-icon")
        if self.path.startswith("/static/"):
            return self._static(self.path.split("?", 1)[0][len("/static/"):])
        if self.path == "/api/state":
            return self._json(self.dash.state())
        if self.path.startswith("/api/file?id="):
            return self._shared_file(self.path.split("id=", 1)[1].split("&")[0])
        if self.path.startswith("/api/turn"):
            tid = self.path.split("id=", 1)[1] if "id=" in self.path else ""
            st = self.dash.turn_state(tid)
            return self._json(st) if st else self._json({"error": "unknown turn"}, 404)
        self._json({"error": "not found"}, 404)

    def _shared_file(self, token: str):
        import mimetypes
        path = SHARED.get(token)
        if not path:
            return self._json({"error": "unknown file"}, 404)
        try:
            data = Path(path).read_bytes()
        except OSError:
            return self._json({"error": "file is gone"}, 404)
        return self._send(200, data, mimetypes.guess_type(path)[0] or "application/octet-stream")

    def _transcribe(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 15_000_000:
            return self._json({"error": "no audio" if n <= 0 else "recording too long"}, 400)
        audio = self.rfile.read(n)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/wav": "wav",
               "audio/mpeg": "mp3"}.get(ctype, "webm")
        from jarvis.speech import TranscriptionError, transcribe
        try:
            text = transcribe(audio, f"voice.{ext}", self.dash.app.cfg, timeout=15, allow_local=False)   # live: fail fast
        except TranscriptionError as e:
            log.warning("dashboard transcription failed: %s", e)
            return self._json({"error": str(e)}, 502)
        return self._json({"text": text})

    def _static(self, rel: str):
        """Serve a file from integrations/static only (sounds for the start-up screen); nothing outside it."""
        import re as _re
        if not _re.fullmatch(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_.-]+)*\.[a-z0-9]+", rel or "") or ".." in rel:
            return self._json({"error": "not found"}, 404)
        path = (STATIC_DIR / rel).resolve()
        ctype = STATIC_TYPES.get(path.suffix.lower())
        if ctype is None or STATIC_DIR.resolve() not in path.parents or not path.is_file():
            return self._json({"error": "not found"}, 404)
        return self._send(200, path.read_bytes(), ctype)

    def do_POST(self):
        if self._refuse():
            return
        if self.path == "/api/transcribe":   # hold-Space talk: raw recorded audio in, text out
            return self._transcribe()
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":   # the page always sends JSON; a form or text/plain post is a blind cross-site one
            return self._json({"error": "send JSON (Content-Type: application/json)"}, 415)
        data = self._body()
        if self.path == "/api/chat":
            msg = (data.get("message") or "").strip()
            if not msg:
                return self._json({"error": "empty message"}, 400)
            return self._json({"turn_id": self.dash.start_turn(msg)})
        if self.path == "/api/task":   # the dashboard's own tick / remove buttons: no AI involved
            from jarvis.memory.personal import personal
            pd = personal(self.dash.app.memory)
            try:
                tid = int(data.get("id"))
            except (TypeError, ValueError):
                return self._json({"error": "bad task id"}, 400)
            action = data.get("action")
            if action == "done":
                ok = pd.complete_task(tid)
            elif action == "delete":
                ok = pd.delete_task(tid)
            else:
                return self._json({"error": "action must be done or delete"}, 400)
            return self._json({"ok": bool(ok)})
        if self.path == "/api/ears":      # the Hey Tony switch: pause or resume his own listening
            e = getattr(self.dash.app, "ears", None)
            if e is None:
                return self._json({"error": "he isn't listening by himself on this computer"}, 404)
            if data.get("action") == "pause":
                e.mute(60 * 24 * 365)
            elif data.get("action") == "resume":
                e.unmute()
            else:
                return self._json({"error": "action must be pause or resume"}, 400)
            return self._json(self.dash.ears_status())
        if self.path == "/api/respond":
            ok = self.dash.respond(data.get("turn_id", ""), data.get("value"))
            return self._json({"ok": ok})
        self._json({"error": "not found"}, 404)


class DashboardServer:
    def __init__(self, app, host: str = "127.0.0.1", port: int = 8765):
        self.dashboard = Dashboard(app)
        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.dashboard = self.dashboard  # type: ignore[attr-defined]
        self.host, self.port = host, self.httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def serve_forever(self):
        self.httpd.serve_forever()

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True, name="dashboard").start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()   # free the port too (shutdown only stops the loop)


ALREADY_RUNNING = 3  # exit code the launchers use to close quietly instead of saying "Tony has stopped"


def _show_todays_brief(app, inbox: "WebOutput") -> None:
    """If today's morning brief was already delivered before this start, show it again in the dashboard."""
    import datetime as dt
    import re as _re
    try:
        b = json.loads(app.memory.kv_get("brief:today", "") or "{}")
    except ValueError:
        return
    if b.get("date") == dt.date.today().isoformat() and b.get("text"):
        h = dt.datetime.now().hour   # the brief was written this morning: greet for the time it is NOW
        part = "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"
        fix = lambda t: _re.sub(r"^\s*Good (morning|afternoon|evening)", part, t, count=1) if t else t
        inbox.notify(fix(b["text"]), False, speech=fix(b.get("speech")))


def already_running(host: str, port: int) -> bool:
    """Is a Tony dashboard already answering on this port? (e.g. an earlier window left open)"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/state", timeout=3) as r:
            return r.status == 200 and b'"name"' in r.read(2000)
    except Exception:
        return False


def run_service(app, open_browser: bool | None = None) -> int:
    import webbrowser

    from jarvis import updater
    if open_browser is None:
        open_browser = not os.environ.get("TONY_NO_BROWSER")

    cfg = app.cfg.get("dashboard", {})
    host, port = cfg.get("host", "127.0.0.1"), int(cfg.get("port", 8765))
    try:
        srv = DashboardServer(app, host, port)
    except OSError:
        if port and already_running(host, port):
            url = f"http://{host}:{port}"
            print(f"Tony is already running at {url} (another window). Opening it.")
            if open_browser:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
            return ALREADY_RUNNING
        print(f"Port {port} is in use by another program. Close it, or run:  jarvis set dashboard.port 8766")
        return 1
    from jarvis.runtime import Runtime
    outputs = [srv.dashboard.inbox]  # proactive messages (brief, reminders, warnings) show in the browser too
    _show_todays_brief(app, srv.dashboard.inbox)
    bot = None
    if os.environ.get("TELEGRAM_BOT_TOKEN"):  # one launch covers the browser and your phone
        try:
            from jarvis.integrations.telegram import from_env
            bot = from_env(app)
            outputs.append(bot)
        except Exception as e:  # never let Telegram trouble stop the dashboard
            print(f"Telegram not started: {e}")
            bot = None
    rt = Runtime(app, outputs)
    app.say = getattr(rt, "say", None)   # background jobs (a coloring book...) report back when they finish
    done = updater.take_marker()
    aside = updater.set_aside_words(updater.take_set_aside_note())
    say = getattr(rt, "say", None) or (lambda *a, **k: None)
    if done:   # we just restarted into a new version
        what = done.get("subject") or "the latest version"
        say(f"🔄 I've updated myself: {what}." + (f"\n{aside}" if aside else ""), alert=bool(aside),
               remember=False, speech="I've just updated myself to the latest version.")   # dashboard AND Telegram
        def _self_test() -> None:               # does the new version still follow instructions? Say so, with proof
            import time as _t
            _t.sleep(90)                         # let start-up finish first
            try:
                from jarvis import selftest
                send = (lambda p, c: [bot.api.send_file(chat, p, c) for chat in bot.chats()]) if bot else None
                selftest.after_update(app, lambda m: say(m, alert=True, remember=False), send)
            except Exception:
                import logging
                logging.getLogger(__name__).warning("self-test after the update failed", exc_info=True)
        threading.Thread(target=_self_test, daemon=True, name="self-test").start()
    elif aside:
        say(f"🔄 {aside}", alert=True, remember=False)
    def _start_with_windows() -> None:          # the Startup-apps shortcut matches startup.with_windows
        try:
            from jarvis import autostart
            done = autostart.sync(app.cfg)
        except Exception:
            import logging
            logging.getLogger(__name__).warning("couldn't set up starting with Windows", exc_info=True)
            return
        if done == "created":
            say("🖥️ From now on I start by myself whenever you turn on the laptop and sign in (minimised, without "
                "opening a browser tab; I'm 'Tony' in Task Manager > Startup apps). Say \"don't start automatically\" "
                "if you'd rather I didn't.", alert=False, remember=False)
    threading.Thread(target=_start_with_windows, daemon=True, name="autostart").start()
    restart = threading.Event()
    watcher = None
    ucfg = updater.settings(app.cfg)
    root = updater.repo_root()
    if os.environ.get("TONY_CHILD"):
        app.restart = restart.set      # "restart yourself": the supervisor starts Tony again
    if os.environ.get("TONY_CHILD") and root:
        watcher = updater.UpdateWatcher(root, ucfg["branch"], ucfg["check_minutes"], srv.dashboard.idle, restart.set,
                                        say=lambda m: say(m, alert=True, remember=False),
                                        local_edits=ucfg["local_edits"])
        watcher.require_tests = ucfg.get("require_tests", True)
        if ucfg["auto"]:
            watcher.start()            # automatic checks; "update yourself" works either way
        app.update_watcher = watcher   # so "update yourself" can run a check right now
    from jarvis.app import warm_up
    warm_up(app)
    rt.start()
    srv.start()
    from jarvis import ears as _ears
    _ears.start(app, notify=lambda t: say(t, alert=False, remember=False),   # hears "Hey Tony" with no browser open
                exchange=lambda said, answer: srv.dashboard.inbox.notify(f"🎙 {said}\n\n{answer}", False, silent=True))
    if bot:
        bot.start()
        if bot.chats():
            print(f"Telegram is on (paired with {len(bot.chats())} account(s)).")
        else:
            print(f"Telegram is on. To pair your phone, send this to your bot:  /pair {bot.pair_code}")
            srv.dashboard.inbox.notify(f"📱 Telegram is on. To link your phone, send this message to your bot: /pair {bot.pair_code}",
                                       False, speech="Telegram is on. Your pairing code is on the screen.")
    print(f"Tony's dashboard is running at {srv.url}  (Ctrl-C to stop)")
    if open_browser:
        try:
            webbrowser.open(srv.url)
        except Exception:
            pass
    code = 0
    try:
        import time
        while not restart.is_set():
            time.sleep(1)
        code = updater.RESTART
    except KeyboardInterrupt:
        pass
    finally:
        from jarvis.app import close_browser
        steps = [("update checks", watcher.stop if watcher else None), ("microphone", _ears.stop), ("dashboard", srv.stop),
                 ("Telegram", bot.stop if bot else None), ("background jobs", rt.stop),
                 ("browser", lambda: close_browser(app)), ("conversation", lambda: app.agent.end_current_session())]
        for what, step in steps:   # one step failing must not skip the rest, or turn a restart into "Tony has stopped"
            if step is None:
                continue
            try:
                step()
            except Exception:
                log.warning("shutting down: closing the %s failed", what, exc_info=True)
    return code
