"""Thin wrapper over any OpenAI-compatible endpoint (Ollama, Groq, Gemini, OpenRouter, ...)."""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from openai import OpenAI

log = logging.getLogger(__name__)

StreamCallback = Callable[[str], None]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string as produced by the model
    extra: dict[str, Any] | None = None   # provider-specific fields to send back unchanged (Gemini's thought signature)


@dataclass
class AssistantMessage:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str = ""
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            d["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments},
                 **({"extra_content": c.extra["extra_content"]} if c.extra and c.extra.get("extra_content") else {})}
                for c in self.tool_calls
            ]
        return d


# Gemini 3 needs each function call in the conversation sent back with the "thought signature" it came with. Calls
# made by another model (e.g. Groq ran out mid-task) have none; this placeholder is what Google documents for them.
SKIP_SIGNATURE = "skip_thought_signature_validator"


def _extra(obj: Any) -> dict[str, Any] | None:
    """Non-standard fields the SDK kept on a tool call (pydantic model_extra), e.g. {"extra_content": {...}}."""
    ex = getattr(obj, "model_extra", None) or {}
    return {"extra_content": ex["extra_content"]} if ex.get("extra_content") else None


def for_provider(provider: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gemini: every earlier tool call carries a thought signature (its own, else the placeholder). Everyone else:
    no Gemini-only fields (strict APIs like Groq reject unknown ones)."""
    out = []
    for m in messages:
        calls = m.get("tool_calls") if m.get("role") == "assistant" else None
        if not calls:
            out.append(m)
            continue
        fixed = []
        for c in calls:
            c = dict(c)
            if provider == "gemini":
                google = ((c.get("extra_content") or {}).get("google") or {})
                if not google.get("thought_signature"):
                    c["extra_content"] = {"google": {**google, "thought_signature": SKIP_SIGNATURE}}
            else:
                c.pop("extra_content", None)
            fixed.append(c)
        out.append({**m, "tool_calls": fixed})
    return out


def flatten_tools(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Earlier tool calls and results rewritten as plain text: a model that rejects the tool history (e.g. Gemini
    over a thought signature) still gets everything that happened, with nothing left to reject."""
    names: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            used = []
            for c in m["tool_calls"]:
                fn = c.get("function") or {}
                names[c.get("id", "")] = fn.get("name", "tool")
                used.append(f"{fn.get('name', 'tool')}({fn.get('arguments', '')})")
            text = ((m.get("content") or "") + "\n" if m.get("content") else "") + "[I called: " + "; ".join(used) + "]"
            out.append({"role": "assistant", "content": text})
        elif role == "tool":
            out.append({"role": "user", "content": f"[Result of {names.get(m.get('tool_call_id', ''), 'the tool')}]:\n"
                                                   f"{m.get('content') or ''}"})
        else:
            out.append(m)
    return out


OLLAMA_RESOLVED: dict[str, str] = {}
VISION = ("vl", "llava", "vision", "moondream", "minicpm-v", "bakllava")


def pick_installed(wanted: str, installed: list[str]) -> str | None:
    """The best installed Ollama model to stand in for one that isn't installed: same family first, never an
    embedding model, a vision model only for a vision slot."""
    vision = any(v in wanted.lower() for v in VISION)
    cands = [n for n in installed if "embed" not in n.lower()
             and any(v in n.lower() for v in VISION) == vision]
    if not cands:
        return None
    family = wanted.split(":")[0].lower()
    for pref in (family, family.rstrip("0123456789."), "qwen", "llama", "gemma", "mistral", "phi"):
        for n in cands:
            if pref and n.lower().startswith(pref):
                return n
    return cands[0]


FIT_SHARE = 0.55          # a local model may use at most this share of the computer's memory (the rest: Windows, apps)
_STARTED: dict[str, bool] = {}


def _ollama_root(base_url: str) -> str:
    return re.sub(r"/v1/?$", "", base_url.rstrip("/"))


def ollama_models(base_url: str) -> list[dict]:
    """Installed local models: [{"name", "size"}] (bytes). Empty if Ollama isn't running."""
    import httpx
    try:
        return [{"name": m.get("name", ""), "size": int(m.get("size") or 0)}
                for m in httpx.get(f"{_ollama_root(base_url)}/api/tags", timeout=5).json().get("models", [])]
    except Exception:
        return []


def ram_bytes() -> int:
    try:
        import psutil
        return int(psutil.virtual_memory().total)
    except Exception:
        return 0


def choose_local(wanted: str, models: list[dict], ram: int) -> tuple[str, str]:
    """The local model to really use: the one asked for if it's installed and fits in memory, else the biggest
    installed one that fits (same family first). -> (model, reason it changed or '')"""
    names = [m["name"] for m in models]
    sizes = {m["name"]: m["size"] for m in models}
    have = wanted if wanted in names else pick_installed(wanted, names)
    if not have:
        return wanted, ""
    reason = "" if have == wanted else f"{wanted} isn't installed"
    if not ram or sizes.get(have, 0) <= ram * FIT_SHARE:
        return have, reason
    vision = any(v in wanted.lower() for v in VISION)
    fitting = [n for n in names if "embed" not in n.lower() and any(v in n.lower() for v in VISION) == vision
               and 0 < sizes.get(n, 0) <= ram * FIT_SHARE]
    if not fitting:
        return have, f"{have} is too big for this computer's {ram / 2**30:.0f} GB memory and nothing smaller is installed"
    family = wanted.split(":")[0].lower()
    best = max(fitting, key=lambda n: (n.lower().startswith(family), sizes[n]))
    return best, f"{have} is too big for this computer's {ram / 2**30:.0f} GB memory"


def smaller_local(current: str, models: list[dict]) -> str | None:
    """The next smaller installed chat model (after the current one was too slow)."""
    sizes = {m["name"]: m["size"] for m in models}
    vision = any(v in current.lower() for v in VISION)
    smaller = [n for n, sz in sizes.items() if "embed" not in n.lower() and any(v in n.lower() for v in VISION) == vision
               and 0 < sz < sizes.get(current, 0)]
    return max(smaller, key=lambda n: sizes[n]) if smaller else None


def start_ollama(base_url: str, wait: float = 20) -> bool:
    """Ollama isn't running: start it (once per session) and wait until it answers."""
    import shutil
    import subprocess
    import time as _t
    root = _ollama_root(base_url)
    if _STARTED.get(root):
        return False
    _STARTED[root] = True
    exe = shutil.which("ollama")
    if not exe and os.name == "nt":
        guess = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
        exe = guess if os.path.isfile(guess) else None
    if not exe:
        return False
    flags = (0x08000000 | 0x00000008) if os.name == "nt" else 0          # no window, detached
    try:
        subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags, start_new_session=(os.name != "nt"))
    except OSError:
        return False
    deadline = _t.monotonic() + wait
    while _t.monotonic() < deadline:
        if ollama_models(base_url) or _reachable(root):
            log.warning("started Ollama (it wasn't running)")
            return True
        _t.sleep(1)
    return False


def _reachable(root: str) -> bool:
    import httpx
    try:
        return httpx.get(root, timeout=2).status_code < 500
    except Exception:
        return False


def ollama_installed(base_url: str) -> list[str]:
    import httpx
    root = re.sub(r"/v1/?$", "", base_url.rstrip("/"))
    try:
        return [m.get("name", "") for m in httpx.get(f"{root}/api/tags", timeout=5).json().get("models", [])]
    except Exception:
        return []


class LLMClient:
    def __init__(self, provider: str, base_url: str, model: str, api_key: str | None, timeout: float = 120,
                 params: dict[str, Any] | None = None):
        self.provider = provider
        self.model = model
        self.params = dict(params or {})  # extra per-model request fields, e.g. {"reasoning_effort": "low"}
        # Ollama ignores the key but the SDK requires a non-empty one.
        self._client = OpenAI(base_url=base_url, api_key=api_key or "not-needed", timeout=timeout, max_retries=0)
        self.base_url = base_url
        if provider == "ollama" and model in OLLAMA_RESOLVED:   # an earlier client found what's really installed
            self.model = OLLAMA_RESOLVED[model]

    @classmethod
    def from_config(cls, provider: str, model: str, providers_cfg: dict[str, Any],
                    params: dict[str, Any] | None = None, timeout: float | None = None) -> "LLMClient | None":
        """Returns None when the provider needs a key that isn't set."""
        p = providers_cfg[provider]
        env = p.get("api_key_env")
        key = os.environ.get(env) if env else None
        if env and not key:
            return None
        return cls(provider, p["base_url"], model, key, timeout=float(timeout or p.get("timeout", 120)), params=params)

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"

    def _check_local(self) -> None:
        """First use of a local model: use one that's installed and fits this computer's memory."""
        if getattr(self, "_checked", False):
            return
        self._checked = True
        models = ollama_models(self.base_url)
        if not models:
            return
        use, why = choose_local(self.model, models, ram_bytes())
        if use != self.model:
            log.warning("local model: %s; using %s instead", why, use)
            OLLAMA_RESOLVED[self.model] = use
            self.model = use

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream_cb: StreamCallback | None = None,
        temperature: float = 0.3,
        json_mode: bool = False,
    ) -> AssistantMessage:
        if self.provider == "ollama":
            self._check_local()
        try:
            return self._chat(for_provider(self.provider, messages), tools, stream_cb, temperature, json_mode)
        except Exception as e:
            detail = error_detail(e)
            if self.provider == "gemini" and "thought_signature" in detail and any(
                    m.get("role") == "tool" or m.get("tool_calls") for m in messages):
                log.warning("gemini rejected the tool history (%s); retrying with it as plain text", detail[:120])
                return self._chat(flatten_tools(messages), tools, stream_cb, temperature, json_mode)
            if self.provider == "ollama" and (getattr(e, "status_code", None) == 404 or "not found" in detail.lower()):
                other = pick_installed(self.model, ollama_installed(self.base_url))
                if other and other != self.model:
                    log.warning("local model %s isn't installed; using %s instead", self.model, other)
                    OLLAMA_RESOLVED[self.model] = other
                    self.model = other
                    return self._chat(messages, tools, stream_cb, temperature, json_mode)
            if self.provider == "ollama" and "connection" in f"{type(e).__name__} {detail}".lower():
                if start_ollama(self.base_url):                   # it wasn't running: start it, then try again
                    self._checked = False
                    self._check_local()
                    return self._chat(messages, tools, stream_cb, temperature, json_mode)
            if self.provider == "ollama" and "timeout" in f"{type(e).__name__} {detail}".lower():
                other = smaller_local(self.model, ollama_models(self.base_url))
                if other:                                          # too slow on this computer: a smaller one
                    log.warning("local model %s was too slow; switching to %s", self.model, other)
                    OLLAMA_RESOLVED[self.model] = other
                    self.model = other
                    return self._chat(messages, tools, stream_cb, temperature, json_mode)
            raise

    def _chat(self, messages, tools, stream_cb, temperature, json_mode) -> AssistantMessage:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature}
        if self.params:
            kwargs["extra_body"] = dict(self.params)
        if tools:
            kwargs["tools"] = tools
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        t0 = time.monotonic()
        if stream_cb is None:
            resp = self._client.chat.completions.create(**kwargs)
            m = resp.choices[0].message
            out = AssistantMessage(
                content=m.content or "",
                tool_calls=[
                    ToolCall(c.id or f"call_{i}", c.function.name, c.function.arguments or "{}", _extra(c))
                    for i, c in enumerate(m.tool_calls or [])
                ],
            )
        else:
            out = self._stream(kwargs, stream_cb)
        out.provider, out.model = self.provider, self.model
        log.info("llm %s %.2fs tools=%d", self.label, time.monotonic() - t0, len(out.tool_calls))
        return out

    def _stream(self, kwargs: dict[str, Any], stream_cb: StreamCallback) -> AssistantMessage:
        content: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        for chunk in self._client.chat.completions.create(stream=True, **kwargs):
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                content.append(delta.content)
                stream_cb(delta.content)
            for tc in delta.tool_calls or []:
                slot = calls.setdefault(tc.index if tc.index is not None else len(calls),
                                        {"id": "", "name": "", "args": "", "extra": None})
                if _extra(tc):
                    slot["extra"] = _extra(tc)
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        return AssistantMessage(
            content="".join(content),
            tool_calls=[
                ToolCall(s["id"] or f"call_{i}", s["name"], s["args"] or "{}", s["extra"]) for i, s in sorted(calls.items())
            ],
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        resp = self._client.embeddings.create(model=self.model, input=texts)
        return [d.embedding for d in resp.data]


def error_detail(e: Exception) -> str:
    """Human-readable error text, including the provider's message even when the
    SDK dropped it. Gemini's OpenAI-compatible API returns errors as a JSON *list*
    ([{"error": {...}}]); the OpenAI SDK only reads a message from a JSON object,
    so str(e) is just 'Error code: 404' and the real reason is lost."""
    text = str(e)
    body = getattr(e, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            msg = err.get("message")
            status = err.get("status")
            extra = " - ".join(str(x) for x in (status, msg) if x)
            if extra and str(msg or "") not in text:
                text = f"{text} - {extra}"
    return text
