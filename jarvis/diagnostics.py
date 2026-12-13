"""'Send me a problem report': one file with what went wrong recently, for the user to forward to whoever fixes Tony.

Tony keeps a short record of his recent turns (what was asked, what he answered, which model, which tools) and of
every tool error, word for word. The report adds his version, update state, which AI models are working or cooling
down (and why), the share retry queue, the last call attempt, timings, the computer, and the end of his log file.
Keys, tokens and passwords are removed from everything in it.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import re
import time
from pathlib import Path

ERRORS, TURNS = "diag:errors", "diag:turns"
KEEP_ERRORS, KEEP_TURNS = 60, 30

_SECRET = re.compile(
    r"\bgsk_[A-Za-z0-9]{20,}|\bsk-or-[A-Za-z0-9_-]{20,}|\bAIza[A-Za-z0-9_-]{20,}|\bAQ\.[A-Za-z0-9_-]{20,}"
    r"|\bnvapi-[A-Za-z0-9_-]{20,}|\bcsk-[A-Za-z0-9]{16,}|\bhf_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bghp_[A-Za-z0-9]{20,}|\bEAA[A-Za-z0-9]{30,}|\b\d{6,12}:[A-Za-z0-9_-]{30,}"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|(?i:(?:access_token|token|password|passwd|secret|api[_-]?key|authorization|cookie)\s*[:=]\s*)(?!(?:set|missing|not set|removed)\b)(?:Bearer\s+)?\S+",
    re.I)


def redact(text: str) -> str:
    """Keys, tokens and passwords out of any text that goes into the report."""
    def sub(m):
        s = m.group(0)
        head = re.match(r"(?i)((?:access_token|token|password|passwd|secret|api[_-]?key|authorization|cookie)\s*[:=]\s*)", s)
        return (head.group(1) if head else "") + "[removed]"
    out = _SECRET.sub(sub, text or "")
    return re.sub(r"(?i)\bmistral\b([^\n]{0,40}?)\b[A-Za-z0-9]{32}\b", r"mistral\1[removed]", out)


import threading

_RING_LOCK = threading.Lock()     # several tasks can finish at once: one read-change-write at a time


def _ring(memory, key: str, item: dict, keep: int) -> None:
    with _RING_LOCK:
        _ring_unlocked(memory, key, item, keep)


def _ring_unlocked(memory, key: str, item: dict, keep: int) -> None:
    try:
        rows = json.loads(memory.kv_get(key, "[]") or "[]")
    except (ValueError, AttributeError):
        rows = []
    rows = (rows + [item])[-keep:]
    try:
        memory.kv_set(key, json.dumps(rows))
    except Exception:
        pass


def record_error(memory, tool: str, args: dict | None, error: str, asked: str = "") -> None:
    """A tool that failed: what it was asked to do and its exact error."""
    if memory is None:
        return
    _ring(memory, ERRORS, {"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "ts": time.time(), "tool": tool,
                           "args": redact(json.dumps(args or {}, ensure_ascii=False))[:300],
                           "error": redact(error)[:700], "asked": redact(asked)[:200]}, KEEP_ERRORS)


def record_turn(memory, asked: str, answer: str, model: str, tools: list[str], seconds: float) -> None:
    if memory is None:
        return
    _ring(memory, TURNS, {"at": dt.datetime.now().strftime("%d %b %H:%M:%S"), "asked": redact(asked)[:400],
                          "answer": redact(answer)[:700], "model": model, "tools": tools[:12],
                          "seconds": round(seconds, 1)}, KEEP_TURNS)


def _rows(memory, key: str) -> list[dict]:
    try:
        return json.loads(memory.kv_get(key, "[]") or "[]")
    except (ValueError, AttributeError):
        return []


def _section(title: str, body: str) -> str:
    return f"\n\n=== {title} ===\n{body.strip() or '(nothing)'}"


def _version() -> str:
    try:
        from jarvis import updater
        root = updater.repo_root()
        if root is None:
            return "not installed from GitHub"
        code, dirty = updater.git(root, "status", "--porcelain", "--untracked-files=no")
        return (f"{updater.head(root)[:10]}  “{updater.subject(root)}”"
                + (f"\nlocally edited files: {', '.join(updater.dirty_files(root)[:8])}" if dirty else ""))
    except Exception as e:
        return f"(couldn't read: {e})"


def _models(router) -> str:
    if router is None:
        return "(no router)"
    lines = []
    now = time.monotonic()
    for role, chain in sorted((getattr(router, "chains", {}) or {}).items()):
        bits = []
        for b in chain:
            st = getattr(router, "state", {}).get(b.label)
            if st is None:
                bits.append(f"{b.label}: not tried yet")
                continue
            cool = f", cooling down {st.cooldown_until - now:.0f}s ({st.reason})" if st.cooldown_until > now else ""
            err = f", last error: {st.last_error}" if st.last_error else ""
            bits.append(f"{b.label}: {st.calls} call(s), {st.failures} failure(s){cool}{err}")
        lines.append(f"{role}:\n  " + "\n  ".join(bits))
    used = getattr(router, "last_used", {}) or {}
    waited = getattr(router, "waited_total", 0.0)
    return "\n".join(lines) + f"\nlast used: {used}\nwaited for busy models in total: {waited:.0f}s"


def _keys() -> str:
    names = ["GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "NVIDIA_API_KEY", "DEEPSEEK_API_KEY",
             "CEREBRAS_API_KEY", "TELEGRAM_BOT_TOKEN", "GITHUB_TOKEN", "HF_TOKEN", "FACEBOOK_PAGE_TOKEN"]
    return ", ".join(f"{n} is {'set' if os.environ.get(n) else 'missing'}" for n in names)


def _settings(cfg: dict) -> str:
    b = (cfg.get("blog") or {})
    br = (cfg.get("browser") or {})
    call = ((cfg.get("telegram") or {}).get("call") or {})
    return (f"browser mode: {br.get('mode', 'private')} ({br.get('app') or 'edge'}), debug port {br.get('debug_port', 9222)}\n"
            f"blog: id {'set' if b.get('blogger_blog_id') else 'NOT set'}, facebook_share {b.get('facebook_share', 'personal')}, "
            f"always_share {b.get('always_share', True)}, auto_sync {b.get('auto_sync', True)}\n"
            f"calls: username {'set' if call.get('username') else 'not set'}, approval_after "
            f"{call.get('approval_after_seconds', 120)}s\n"
            f"approval mode: {(cfg.get('approval') or {}).get('mode', 'actions')}")


def _computer() -> str:
    bits = [f"{platform.system()} {platform.release()}, Python {platform.python_version()}"]
    try:
        import psutil
        vm = psutil.virtual_memory()
        du = psutil.disk_usage(str(Path.home()))
        bits.append(f"memory {vm.used / 2**30:.1f}/{vm.total / 2**30:.1f} GB used, disk {du.free / 2**30:.0f} GB free")
    except Exception:
        pass
    try:
        from jarvis.integrations.browser import chrome_path, debug_port_up, find_edge
        bits.append(f"Edge: {find_edge() or 'not found'}; Chrome: {chrome_path() or 'not found'}; Tony's Edge window "
                    f"{'is' if debug_port_up(9222) else 'is NOT'} connected, his Chrome window "
                    f"{'is' if debug_port_up(9223) else 'is NOT'}")
    except Exception:
        pass
    return "\n".join(bits)


def _shares(memory) -> str:
    try:
        q = json.loads(memory.kv_get("blog:share_retry", "[]") or "[]")
    except (ValueError, AttributeError):
        q = []
    if not q:
        return "no shares waiting to be retried"
    return "\n".join(f"- {x.get('net')}: “{x.get('title') or x.get('url')}”, {x.get('tries', 0)} retry(s) so far, next "
                     f"{dt.datetime.fromtimestamp(x.get('next_at', 0)):%d %b %H:%M}" for x in q)


def _calls(cfg: dict) -> str:
    try:
        from jarvis.integrations import phone_call
        return phone_call.status_text(cfg)
    except Exception as e:
        return f"(couldn't read: {e})"


def _stats_page(memory) -> str:
    try:
        import json
        d = json.loads(memory.kv_get("blog:stats_page_unread", "") or "{}")
    except Exception:
        d = {}
    if not d:
        return "(nothing kept: it was read fine, or not opened yet)"
    return f"[{d.get('at', '')}] {d.get('url', '')}\n{d.get('text', '')}"


def _log_tail(lines: int = 120) -> str:
    try:
        from jarvis.logfile import tail
        return tail(lines)
    except Exception as e:
        return f"(couldn't read the log: {e})"


def build_report(cfg: dict, memory, router=None) -> str:
    errors = _rows(memory, ERRORS)
    turns = _rows(memory, TURNS)
    from collections import Counter
    top = Counter(e["tool"] for e in errors).most_common(6)
    summary = (f"{len(errors)} tool error(s) recorded, most from: " + ", ".join(f"{t} ({n})" for t, n in top)
               if errors else "no tool errors recorded")
    try:
        from jarvis.speed import recent, report as speed_report
        speed = speed_report(recent(memory))
    except Exception as e:
        speed = f"(couldn't read: {e})"
    parts = [f"TONY PROBLEM REPORT — {dt.datetime.now():%A %d %B %Y, %H:%M}",
             "(Keys, tokens and passwords are removed. Forward this file to whoever is fixing Tony.)",
             _section("Summary", summary),
             _section("Version", _version()),
             _section("Recent tool errors (newest last, word for word)",
                      "\n\n".join(f"[{e['at']}] {e['tool']} {e['args']}\n  asked: {e['asked']}\n  ERROR: {e['error']}"
                                  for e in errors[-25:])),
             _section("Recent conversation (what was asked, what Tony answered)",
                      "\n\n".join(f"[{t['at']}] ({t['seconds']}s, {t['model']}, tools: {', '.join(t['tools']) or 'none'})"
                                  f"\n  USER: {t['asked']}\n  TONY: {t['answer']}" for t in turns[-15:])),
             _section("AI models", _models(router)),
             _section("Speed", speed),
             _section("Facebook/X shares waiting", _shares(memory)),
             _section("Blogger Stats page as last seen when no 'today' figure could be read on it", _stats_page(memory)),
             _section("Telegram calls", _calls(cfg)),
             _section("Settings (no secrets)", _settings(cfg) + "\nkeys: " + _keys()),
             _section("Computer", _computer()),
             _section("End of the log file", _log_tail())]
    return redact("".join(parts)) + "\n"


def save_report(cfg: dict, memory, router=None, folder: Path | None = None) -> Path:
    from jarvis.config import expand
    folder = folder or expand((cfg.get("python") or {}).get("workdir", "~/jarvis-workspace")) / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"tony-problem-report-{dt.datetime.now():%Y%m%d-%H%M}.txt"
    path.write_text(build_report(cfg, memory, router), encoding="utf-8")
    return path
