"""Thin wrapper over any OpenAI-compatible endpoint (Ollama, Groq, Gemini, OpenRouter, ...)."""
from __future__ import annotations

import logging
import os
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
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in self.tool_calls
            ]
        return d


class LLMClient:
    def __init__(self, provider: str, base_url: str, model: str, api_key: str | None, timeout: float = 120,
                 params: dict[str, Any] | None = None):
        self.provider = provider
        self.model = model
        self.params = dict(params or {})  # extra per-model request fields, e.g. {"reasoning_effort": "low"}
        # Ollama ignores the key but the SDK requires a non-empty one.
        self._client = OpenAI(base_url=base_url, api_key=api_key or "not-needed", timeout=timeout, max_retries=0)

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

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream_cb: StreamCallback | None = None,
        temperature: float = 0.3,
        json_mode: bool = False,
    ) -> AssistantMessage:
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
                    ToolCall(c.id or f"call_{i}", c.function.name, c.function.arguments or "{}")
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
                slot = calls.setdefault(tc.index if tc.index is not None else len(calls), {"id": "", "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        return AssistantMessage(
            content="".join(content),
            tool_calls=[
                ToolCall(s["id"] or f"call_{i}", s["name"], s["args"] or "{}") for i, s in sorted(calls.items())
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
