"""Role-based routing with resilient fallback.

For each request the router walks the role's chain and, per backend:
- skips it while it's cooling down (after a rate limit, outage or auth failure),
- skips it when the client-side budget (requests/minute, requests/day from `limits` in config) is used up,
  so free tiers are spread across providers instead of hammered into 429s,
- retries once on transient errors (timeouts, 5xx, dropped connections),
- on 429 honours Retry-After, then moves to the next provider immediately,
- on 401/403/404 (bad key, no access, unknown model) disables that backend for an hour,
- on 400 moves on without penalty (often a provider-specific request quirk).
If every backend is cooling down briefly, it waits (up to `routing.max_wait_seconds`) and tries again.
A stream that already showed text to the user is never silently restarted on another provider."""
from __future__ import annotations

import datetime as dt
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .client import AssistantMessage, LLMClient, error_detail

log = logging.getLogger(__name__)

RATE_LIMIT_DEFAULT_COOLDOWN = 30.0
TRANSIENT_COOLDOWN = 20.0
DISABLE_COOLDOWN = 3600.0
CREDITS_COOLDOWN = 24 * 3600.0     # a paid model whose credits ran out: a day off (an hour changes nothing)
CREDITS = re.compile(r"more credits|insufficient (credits|balance|funds)|payment required|out of credits", re.I)
AFFORD = re.compile(r"can only afford (\d+)", re.I)   # OpenRouter: "...requested up to 2000 tokens, but can only afford 731"
MIN_AFFORD = 400                   # fewer answer tokens than this isn't worth using (tool calls would be cut off)


class ChatBackend(Protocol):
    label: str

    def chat(self, messages, tools=None, stream_cb=None, temperature=0.3, json_mode=False) -> AssistantMessage: ...


class AllProvidersFailed(RuntimeError):
    pass


class PartialStreamError(RuntimeError):
    """The provider failed after text was already streamed to the user."""


@dataclass
class BackendState:
    cooldown_until: float = 0.0
    reason: str = ""
    recent: deque = field(default_factory=deque)   # monotonic timestamps of calls in the last minute
    day: str = ""
    day_calls: int = 0
    calls: int = 0
    failures: int = 0
    rate_limited: int = 0
    last_error: str = ""        # short text of the most recent failure
    last_error_at: float = 0.0


def classify(e: Exception) -> tuple[str, float | None]:
    """-> (kind, retry_after_seconds). kind: rate_limit | transient | disable | bad_request."""
    status = getattr(e, "status_code", None)
    name = type(e).__name__
    retry_after = None
    resp = getattr(e, "response", None)
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            ra = headers.get("retry-after")
            retry_after = float(ra) if ra else None
        except (TypeError, ValueError):
            retry_after = None
    blob = f"{e} {getattr(e, 'body', '') or ''}"  # Gemini's error body is a list the SDK doesn't fold into str(e)
    if retry_after is None:  # Gemini puts it in the body: "retryDelay": "31s"
        m = re.search(r"retry[_ -]?(?:after|delay)\D{0,6}(\d+(?:\.\d+)?)", blob, re.I)
        retry_after = float(m.group(1)) if m else None
    from .client import LocalMemoryError
    if isinstance(e, LocalMemoryError):
        return "bad_request", None   # retrying this second won't free memory; the next message tries again
    if status == 402 or re.search(r"more credits|insufficient (credits|balance|funds)|payment required", blob, re.I):
        return "disable", None   # out of paid credits: waiting a minute won't help
    if status == 429 or name == "RateLimitError" or re.search(r"rate.?limit|quota|resource.?exhausted|too many requests", blob, re.I):
        return "rate_limit", retry_after
    if status in (401, 403, 404) or name in ("AuthenticationError", "PermissionDeniedError", "NotFoundError"):
        return "disable", None
    if status in (400, 413, 422) or name in ("BadRequestError", "UnprocessableEntityError"):
        return "bad_request", None
    return "transient", None  # timeouts, connection errors, 5xx, anything unexpected


def _unload_later(b, after: float = 120) -> None:
    import threading
    model = getattr(b, "model", "")
    if model and "embed" not in model:
        t = threading.Timer(after, lambda: ollama_unload(model))
        t.daemon = True
        t.start()


def trim_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The system prompt plus everything from the latest user message on (keeps tool call/result pairs intact)."""
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=None)
    if last_user is None:
        return messages
    head = [m for m in messages[:1] if m.get("role") == "system"]
    return head + messages[last_user:]


def _span(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{max(1, s)} seconds"
    if s < 5400:
        return f"{round(s / 60)} minutes"
    return f"{s / 3600:.1f} hours"


def friendly(e: Exception) -> str:
    """What to tell the user when no model could answer."""
    return getattr(e, "friendly", "") or "None of my AI models answered just now. Please try again in a minute."


class Router:
    def __init__(self, chains: dict[str, list[ChatBackend]], limits: dict[str, dict] | None = None,
                 max_wait: float = 20.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, today: Callable[[], str] | None = None):
        self.chains = chains
        self.limits = limits or {}
        self.max_wait = max_wait
        self.clock, self.sleep = clock, sleep
        self.today = today or (lambda: dt.date.today().isoformat())
        self.last_used: dict[str, str] = {}
        self.state: dict[str, BackendState] = {}
        self._modes: dict[str, dict[str, list[ChatBackend]]] = {}
        self.mode: str = "online"
        self.waited_total = 0.0       # seconds spent waiting for busy models (for "why are you slow?")
        self.failovers = 0            # times a model failed and the next one had to answer

    def set_mode(self, mode: str) -> None:
        """Switch between 'online' (cloud models) and 'offline' (local Ollama) at runtime. The swap is visible to
        everything holding this router (agent, skills, proactive) because chains is replaced in place."""
        if mode not in self._modes:
            raise ValueError(f"unknown mode '{mode}' (have: {', '.join(self._modes) or 'none'})")
        self.chains = dict(self._modes[mode])
        self.mode = mode

    def available_modes(self) -> dict[str, bool]:
        """Which modes actually have a usable chat chain right now."""
        return {m: bool(chains.get("chat")) for m, chains in self._modes.items()}

    # ---- bookkeeping -------------------------------------------------------------
    def _st(self, b: ChatBackend) -> BackendState:
        return self.state.setdefault(b.label, BackendState())

    @staticmethod
    def _provider(b: ChatBackend) -> str:
        return getattr(b, "provider", "") or b.label.split("/", 1)[0]

    def _budget_wait(self, b: ChatBackend, st: BackendState, now: float) -> float:
        """0 if a call is allowed now, else seconds until it is (inf when today's quota is spent)."""
        lim = self.limits.get(self._provider(b), {})
        if st.day != self.today():
            st.day, st.day_calls = self.today(), 0
        if lim.get("rpd") and st.day_calls >= lim["rpd"]:
            return float("inf")
        while st.recent and now - st.recent[0] >= 60:
            st.recent.popleft()
        if lim.get("rpm") and len(st.recent) >= lim["rpm"]:
            return 60 - (now - st.recent[0])
        return 0.0

    def _record(self, st: BackendState, now: float) -> None:
        st.recent.append(now)
        st.day_calls += 1
        st.calls += 1

    # ---- main entry ----------------------------------------------------------------
    def chat(self, role: str, messages: list[dict[str, Any]], **kwargs: Any) -> AssistantMessage:
        chain = self.chains.get(role) or []
        if not chain:
            raise AllProvidersFailed(f"no providers configured for role '{role}' (missing API keys?)")
        # heavy jobs (e.g. writing a blog post) may wait longer for rate limits, and skip the small local model
        max_wait = kwargs.pop("max_wait", None)
        max_wait = self.max_wait if max_wait is None else float(max_wait)
        if kwargs.pop("skip_local", False):
            remote = [b for b in chain if self._provider(b) != "ollama"]
            chain = remote or chain  # offline mode: local is all there is
        exclude = set(kwargs.pop("exclude", None) or ())
        if exclude:              # models already tried for this job (e.g. their code was unusable): the others only
            chain = [b for b in chain if b.label not in exclude]
            if not chain:
                raise AllProvidersFailed(f"no other model left for role '{role}'")
        user_cb = kwargs.get("stream_cb")
        emitted = [False]
        if user_cb is not None:
            def cb(s: str) -> None:
                emitted[0] = True
                user_cb(s)
            kwargs["stream_cb"] = cb

        errors: list[str] = []
        waited = 0.0
        while True:
            for b in chain:
                st = self._st(b)
                now = self.clock()
                if st.cooldown_until > now or self._budget_wait(b, st, now) > 0:
                    continue
                send = messages
                for attempt in range(2):
                    self._record(st, self.clock())
                    try:
                        msg = b.chat(send, **kwargs)
                        self.last_used[role] = b.label
                        st.reason = ""
                        if self._provider(b) == "ollama" and role != "embed":
                            _unload_later(b)   # don't let a big local model sit in memory slowing the laptop
                        return msg
                    except Exception as e:
                        st.failures += 1
                        if emitted[0]:
                            raise PartialStreamError(f"{b.label} failed mid-answer: {e}") from e
                        kind, retry_after = classify(e)
                        log.warning("provider %s (%s) failed for role %s: %s", b.label, kind, role, error_detail(e))
                        # too big for this model's free tier: try once more without the older conversation
                        if attempt == 0 and send is messages and re.search(
                                r"too large|tokens per minute|context length|maximum context|reduce the length",
                                f"{e} {getattr(e, 'body', '') or ''}", re.I):
                            short = trim_history(messages)
                            if len(short) < len(messages):
                                send = short
                                continue
                        blob = f"{e} {getattr(e, 'body', '') or ''}"
                        if getattr(e, "status_code", None) == 402 or CREDITS.search(blob):
                            # a paid model and the balance is low: it says how much it still pays for. Enough for a
                            # useful answer -> ask for a shorter one; otherwise a day off (not an hour, and not a
                            # 'problem' to keep switching back on: topping up is the user's money to decide on)
                            m = AFFORD.search(blob)
                            cap = int(m.group(1)) if m else 0
                            params = getattr(b, "params", None)
                            cur = int(params.get("max_tokens") or 0) if isinstance(params, dict) else 0
                            if attempt == 0 and isinstance(params, dict) and cap >= MIN_AFFORD and (not cur or cap < cur):
                                params["max_tokens"] = cap - 50
                                log.warning("%s: low credits; answers capped at %d tokens", b.label, cap - 50)
                                continue
                            now = self.clock()
                            st.cooldown_until, st.reason = now + CREDITS_COOLDOWN, "out of credits"
                            st.last_error, st.last_error_at = f"credits: {error_detail(e)[:140]}", now
                            errors.append(f"{b.label}: out of credits: {error_detail(e)[:160]}")
                            self.failovers += 1
                            break
                        # a dropped connection is worth one quick retry; a timeout is not (it would just
                        # wait the full timeout again before falling back to the next provider)
                        if kind == "transient" and attempt == 0 and "timeout" not in type(e).__name__.lower():
                            self.sleep(0.5)
                            continue
                        now = self.clock()
                        if kind == "rate_limit":
                            st.rate_limited += 1
                            st.cooldown_until, st.reason = now + (retry_after or RATE_LIMIT_DEFAULT_COOLDOWN), "rate limited"
                        elif kind == "disable":
                            st.cooldown_until, st.reason = now + DISABLE_COOLDOWN, f"disabled: {error_detail(e)[:80]}"
                        elif kind == "transient":
                            st.cooldown_until, st.reason = now + TRANSIENT_COOLDOWN, "unreachable"
                        st.last_error, st.last_error_at = f"{kind}: {error_detail(e)[:140]}", now
                        errors.append(f"{b.label}: {kind}: {error_detail(e)[:160]}")
                        self.failovers += 1
                        break
            now = self.clock()
            waits = []
            for b in chain:  # only rate limits and per-minute budgets are worth waiting for; outages and bad keys aren't
                st = self._st(b)
                if st.cooldown_until > now and st.reason == "rate limited":
                    waits.append(st.cooldown_until - now)
                elif st.cooldown_until <= now:
                    w = self._budget_wait(b, st, now)
                    if 0 < w < float("inf"):
                        waits.append(w)
            if not waits:
                break
            pause = min(waits)
            if waited + pause > max_wait:
                break
            log.info("all providers for %s busy; waiting %.1fs", role, pause)
            self.sleep(pause + 0.05)
            waited += pause + 0.05
            self.waited_total += pause + 0.05
        quota = [b.label for b in chain if self._budget_wait(b, self._st(b), self.clock()) == float("inf")]
        detail = "\n  ".join(errors + [f"{q}: daily request budget used up" for q in quota]) or "every provider is cooling down"
        err = AllProvidersFailed(f"all providers failed for '{role}':\n  {detail}")
        err.friendly = self.why_unavailable(role)
        raise err

    def only_local_left(self, role: str = "chat") -> bool:
        """Every online model for this role is out right now, so the next answer comes from the laptop's own model."""
        chain = self.chains.get(role) or []
        now = self.clock()
        cloud = [b for b in chain if self._provider(b) != "ollama"]
        if not cloud or len(cloud) == len(chain):
            return False
        return all(self._st(b).cooldown_until > now or self._budget_wait(b, self._st(b), now) > 0 for b in cloud)

    def why_unavailable(self, role: str = "chat") -> str:
        """Plain words for the user: which models are out, why, and when each one is back."""
        now = self.clock()
        parts, soonest = [], None
        for b in self.chains.get(role) or []:
            st = self._st(b)
            name = b.label.split("/", 1)[0].capitalize() + " (" + b.label.split("/")[-1] + ")"
            left = st.cooldown_until - now
            if self._budget_wait(b, st, now) == float("inf"):
                parts.append(f"{name}: today's free allowance is used up")
            elif left > 0:
                local_why = ""
                if self._provider(b) == "ollama" and st.reason == "unreachable":
                    err = (st.last_error or "").lower()
                    local_why = ("too slow on this computer (a smaller local model would answer: jarvis local-model "
                                 "qwen2.5:7b-instruct)" if "timeout" in err or "timed out" in err else
                                 "Ollama isn't running and I couldn't start it (open the Ollama app)"
                                 if "connection" in err else "")
                why = local_why or {"rate limited": "free allowance used up for now", "unreachable": "not answering"}.get(
                    st.reason, "out of credits" if "credit" in st.reason.lower() or "402" in st.reason else
                    ("not installed on this computer (run  jarvis local-model  to install one)"
                     if self._provider(b) == "ollama" and "not found" in st.reason.lower() else
                     "key or model problem") if st.reason.startswith("disabled") else st.reason or "busy")
                parts.append(f"{name}: {why}, back in {_span(left)}")
                if st.reason in ("rate limited", "unreachable"):
                    soonest = left if soonest is None else min(soonest, left)
            elif st.last_error and now - st.last_error_at < 300:   # tried just now and refused (no waiting helps)
                detail = " ".join(st.last_error.split())
                if self._provider(b) == "ollama" and "free memory" in detail:   # see LLMClient._make_room
                    parts.append(f"{name}, my offline model: {detail.split(': ', 1)[-1]}")
                    continue
                why = ("the request was too big for its free tier" if re.search(r"too large|413|tokens per minute|context length|maximum context", detail, re.I)
                       else "it refused the request")
                parts.append(f"{name}: {why} [{detail[:110]}]")
        if not parts:
            return "None of my AI models answered just now. Please try again in a minute."
        tail = f" Try again in about {_span(soonest)}." if soonest else ""
        return "All my AI models are unavailable right now. " + "; ".join(parts) + "." + tail

    # ---- introspection -------------------------------------------------------------
    def describe(self) -> dict[str, list[str]]:
        return {role: [b.label for b in chain] for role, chain in self.chains.items()}

    def stats(self) -> list[str]:
        now = self.clock()
        seen, out = set(), []
        for chain in self.chains.values():
            for b in chain:
                if b.label in seen:
                    continue
                seen.add(b.label)
                st = self._st(b)
                lim = self.limits.get(self._provider(b), {})
                cool = f", cooling down {st.cooldown_until - now:.0f}s ({st.reason})" if st.cooldown_until > now else ""
                quota = f"/{lim['rpd']}" if lim.get("rpd") else ""
                out.append(f"{b.label}: {st.day_calls}{quota} today, {st.failures} failures, {st.rate_limited} rate limits{cool}")
        return out

    def pin(self, role: str, label: str) -> bool:
        """Move the backend with this label to the front of the chain."""
        chain = self.chains.get(role, [])
        for i, b in enumerate(chain):
            if b.label == label:
                chain.insert(0, chain.pop(i))
                return True
        return False


def _local(cfg: dict[str, Any], role: str, spec: dict) -> str:
    """The model to run for this entry: `local_model` (if set) replaces the built-in local model for text roles."""
    chosen = str(cfg.get("local_model") or "").strip()
    return chosen if chosen and spec["provider"] == "ollama" and role != "vision" else spec["model"]


def _online_chains(cfg: dict[str, Any]) -> dict[str, list[ChatBackend]]:
    providers = cfg["providers"]
    chains: dict[str, list[ChatBackend]] = {}
    for role, specs in cfg["roles"].items():
        chain = []
        for spec in specs:
            client = LLMClient.from_config(spec["provider"], _local(cfg, role, spec), providers, spec.get("params"),
                                           timeout=spec.get("timeout"))
            if client is None:
                log.info("skipping %s/%s for role %s: API key not set", spec["provider"], spec["model"], role)
                continue
            chain.append(client)
        chains[role] = chain
    return chains


def _offline_chains(cfg: dict[str, Any]) -> dict[str, list[ChatBackend]]:
    providers = cfg["providers"]
    chains = {}
    for role, spec in cfg.get("offline", {}).items():
        client = LLMClient.from_config(spec["provider"], _local(cfg, role, spec), providers, spec.get("params"))
        chains[role] = [client] if client else []
    return chains


def build_router(cfg: dict[str, Any], offline: bool = False) -> Router:
    opts = {"limits": cfg.get("limits", {}), "max_wait": float(cfg.get("routing", {}).get("max_wait_seconds", 60))}
    modes = {"online": _online_chains(cfg), "offline": _offline_chains(cfg)}
    start = "offline" if offline else "online"
    r = Router(dict(modes[start]), **opts)
    r._modes = modes
    r.mode = start
    return r


def build_embedder(cfg: dict[str, Any]) -> LLMClient | None:
    e = cfg.get("embeddings")
    if not e:
        return None
    from jarvis.llm.embed import TIMEOUT
    try:
        timeout = float(e.get("timeout") or TIMEOUT)
    except (TypeError, ValueError):
        timeout = TIMEOUT
    return LLMClient.from_config(e["provider"], e["model"], cfg["providers"], timeout=timeout)


def ollama_loaded(base: str = "http://127.0.0.1:11434") -> list[dict]:
    """Models Ollama currently holds in memory: [{"name", "gb"}] (empty if Ollama isn't running)."""
    import httpx
    try:
        r = httpx.get(f"{base}/api/ps", timeout=3)
        return [{"name": m.get("name", ""), "gb": round((m.get("size") or 0) / 2**30, 1)} for m in r.json().get("models", [])]
    except Exception:
        return []


def ollama_unload(name: str, base: str = "http://127.0.0.1:11434") -> bool:
    """Free the memory a local model is using (it reloads by itself next time it's needed)."""
    import httpx
    try:
        httpx.post(f"{base}/api/generate", json={"model": name, "keep_alive": 0}, timeout=10)
        return True
    except Exception:
        return False


def free_local_memory(keep: tuple[str, ...] = ("embed",)) -> list[str]:
    """Unload local chat models (not the small memory/search model): they can fill a 12 GB laptop's RAM."""
    freed = []
    for m in ollama_loaded():
        if not any(k in m["name"] for k in keep) and ollama_unload(m["name"]):
            freed.append(f"{m['name']} ({m['gb']} GB)")
    return freed
