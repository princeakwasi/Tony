"""Ollama, Tony's local AI. It runs his meaning-matching (embeddings: finding the right memory and picking the right
tool by what a message MEANS, not just its words) and his offline back-up model. Without it Tony still works, on
keywords only. He installs it, starts it and downloads the embedding model himself (self-repair)."""
from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

WINGET = {"id": "Ollama.Ollama", "name": "Ollama", "source": "winget"}
BREW = {"id": "ollama", "name": "ollama", "source": "formula"}
LINUX_INSTALL = "curl -fsSL https://ollama.com/install.sh | sh"
FAILED = "repair:ollama_failed"
QUIET_DAYS = 3            # after a failed attempt: not retried by himself for this long (asking still works)
INSTALL_GB = 6.0          # Ollama's own docs: at least 4 GB installed on Windows (it bundles GPU libraries), plus its
                          # ~1.5 GB installer while it installs, plus the 0.3 GB embedding model
KEEP_FREE_GB = 8.0        # still free afterwards: below this Tony already calls the disk low (repair._disk), and a
                          # nearly full C: drive makes Windows and every program on it fail
PULL_GB = 2.0             # just the embedding model (0.3 GB), with room to spare
PULL_TIMEOUT = 1800.0
CATCH_UP_BATCH = 16       # facts embedded per request while catching up, with a pause between, so the user's own
CATCH_UP_PAUSE = 0.5      # messages still get through and the computer isn't pinned at full load


def embed_model(cfg: dict | None) -> str:
    """The Ollama embedding model Tony's settings use ('' = embeddings aren't on Ollama)."""
    e = (cfg or {}).get("embeddings") or {}
    return str(e.get("model") or "") if e.get("provider") == "ollama" else ""


def base_url(cfg: dict | None) -> str:
    return ((((cfg or {}).get("providers") or {}).get("ollama") or {}).get("base_url")
            or "http://localhost:11434/v1")


def root(cfg: dict | None) -> str:
    from jarvis.llm.client import _ollama_root
    return _ollama_root(base_url(cfg))


def exe() -> str:
    found = shutil.which("ollama")
    if found:
        return found
    if os.name == "nt":
        places = [os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")]
    elif platform.system() == "Darwin":
        places = ["/opt/homebrew/bin/ollama", "/usr/local/bin/ollama", "/Applications/Ollama.app/Contents/Resources/ollama"]
    else:
        places = ["/usr/local/bin/ollama", "/usr/bin/ollama"]
    return next((p for p in places if os.path.isfile(p)), "")


def has_model(names: list[str], model: str) -> bool:
    base = model.split(":")[0]
    return any(n == model or n.split(":")[0] == base for n in names)


def state(cfg: dict | None, *, models: Callable[[str], list[str]] | None = None,
          find_exe: Callable[[], str] | None = None) -> dict:
    """{'installed', 'running', 'model'}: what's there right now."""
    from jarvis.llm.client import _reachable, ollama_installed
    names = (models or ollama_installed)(base_url(cfg))
    running = bool(names) or _reachable(root(cfg))
    return {"installed": running or bool((find_exe or exe)()), "running": running,
            "model": has_model(names, embed_model(cfg))}


def disk_free_gb() -> float:
    return shutil.disk_usage(os.path.expanduser("~")).free / 2**30


def room_to_install(free: float | None = None) -> str:
    """'' when there's room to install Ollama and still leave the computer enough; else why not, in words."""
    free = disk_free_gb() if free is None else free
    if free < INSTALL_GB + KEEP_FREE_GB:
        return (f"only {free:.1f} GB is free: Ollama takes about {INSTALL_GB:.0f} GB and I always leave at least "
                f"{KEEP_FREE_GB:.0f} GB free for the computer itself")
    return ""


def _system() -> str:
    return platform.system()


def can_install() -> bool:
    return _system() in ("Windows", "Darwin")


def failed_lately(memory, now: float | None = None) -> str:
    """Why the last attempt failed, if it was within QUIET_DAYS ('' = no recent failure)."""
    try:
        d = json.loads(memory.kv_get(FAILED, "{}") or "{}") if memory is not None else {}
    except Exception:
        return ""
    if (now or time.time()) - float(d.get("at", 0)) < QUIET_DAYS * 86400:
        return str(d.get("why", "")) or "it failed"
    return ""


def _remember_failure(memory, why: str) -> None:
    if memory is not None:
        try:
            memory.kv_set(FAILED, json.dumps({"at": time.time(), "why": why[:300]}))
        except Exception:
            pass


def install(runner=None) -> str:
    """Install Ollama with the computer's own app installer (winget / Homebrew). -> words; raises if it can't."""
    if _system() == "Darwin":
        from jarvis.integrations import brew as tool
        pkg = BREW
        if not tool.available():
            raise RuntimeError("Homebrew (the Mac's app installer) isn't on this Mac, so I can't install Ollama by "
                               "myself. Install it from ollama.com, or let me set up Homebrew first")
    elif _system() == "Windows":
        from jarvis.integrations import winget as tool
        pkg = WINGET
        if not tool.available():
            raise RuntimeError("winget (Windows' app installer, 'App Installer' in the Microsoft Store) isn't on this "
                               "computer, so I can't install Ollama by myself. Install it from ollama.com")
    else:
        raise RuntimeError(f"on Linux, Ollama is installed with its own script (it asks for your password): "
                           f"{LINUX_INSTALL}")
    ok, words = tool.install(pkg, runner=runner)
    if not ok:
        raise RuntimeError(f"Ollama didn't install: {words}")
    return f"Ollama {words}"


def start(cfg: dict | None) -> bool:
    """Start Ollama now, even if starting it already failed earlier in this session (it may have just been
    installed)."""
    from jarvis.llm import client
    client._STARTED.pop(root(cfg), None)
    return client.start_ollama(base_url(cfg), wait=30)


def pull(cfg: dict | None, model: str, post: Callable | None = None) -> None:
    """Download a model into Ollama (blocks until done). Raises with Ollama's own words if it fails."""
    import httpx
    post = post or httpx.post
    r = post(f"{root(cfg)}/api/pull", json={"model": model, "stream": False}, timeout=PULL_TIMEOUT)
    try:
        body = r.json()
    except Exception:
        body = {}
    if getattr(r, "status_code", 200) >= 400 or body.get("error") or body.get("status") not in (None, "success"):
        raise RuntimeError(f"Ollama couldn't download {model}: {body.get('error') or body.get('status') or r.status_code}")


def switch_on(app) -> str:
    """Meaning-matching back on: the embedder, then (in the background) the tool index and any facts saved while
    it was off. -> words; raises if the model still doesn't answer."""
    emb = getattr(app, "embedder", None)
    if emb is None or not emb.switch_on():
        raise RuntimeError("Ollama is there, but the embedding model didn't answer")

    def catch_up():
        try:
            reg = getattr(app, "registry", None)
            if reg is not None:
                reg.warm()
            mem = getattr(app, "memory", None)
            if mem is not None and hasattr(mem, "embed_missing_facts"):
                n = mem.embed_missing_facts(batch=CATCH_UP_BATCH, pause=CATCH_UP_PAUSE)
                if n:
                    log.warning("local AI: gave %d saved fact(s) their meaning vectors", n)
        except Exception:
            log.exception("local AI: catching up the indexes failed")

    threading.Thread(target=catch_up, daemon=True, name="embeddings-catch-up").start()
    return "switched my meaning-matching back on"


def ready(app) -> bool:
    cfg = getattr(app, "cfg", {}) or {}
    st = state(cfg)
    emb = getattr(app, "embedder", None)
    return st["running"] and st["model"] and emb is not None and emb.available


def setup(app, *, runner=None, free_gb: Callable[[], float] | None = None, post: Callable | None = None) -> str:
    """Whatever is missing, in order: install, start, download the model, switch meaning-matching on.
    -> what was done, in words; raises (and remembers the failure) if a step fails."""
    cfg = getattr(app, "cfg", {}) or {}
    memory = getattr(app, "memory", None)
    model = embed_model(cfg)
    did: list[str] = []
    try:
        free_gb = free_gb or disk_free_gb
        st = state(cfg)
        if not st["installed"]:
            why = room_to_install(free_gb())
            if why:
                raise RuntimeError(why + ", so I didn't install it")
            did.append(install(runner=runner))
            st = state(cfg)
        if not st["running"]:
            if not start(cfg):
                raise RuntimeError("Ollama is installed but didn't start")
            did.append("started Ollama")
            st = state(cfg)
        if not st["model"]:
            free = free_gb()
            if free < PULL_GB:
                raise RuntimeError(f"only {free:.1f} GB is free, too little to download its {model} model safely")
            pull(cfg, model, post=post)
            did.append(f"downloaded its {model} model")
        did.append(switch_on(app))
    except Exception as e:
        _remember_failure(memory, str(e))
        raise RuntimeError("; ".join(did + [str(e)]) if did else str(e)) from e
    return "; ".join(did)
