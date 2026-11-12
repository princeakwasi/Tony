"""Recover tool calls that small models emit as plain text instead of structured tool_calls."""
from __future__ import annotations

import json
import re
from typing import Any

from jarvis.llm.client import ToolCall

_FENCE = re.compile(r"```(?:json|tool_call)?\s*(.*?)```", re.S)
_TAG = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def _candidates(text: str) -> list[str]:
    found = _TAG.findall(text) + _FENCE.findall(text)
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        found.append(stripped)
    return found


def _as_calls(obj: Any, known: set[str]) -> list[tuple[str, dict]]:
    items = obj if isinstance(obj, list) else [obj]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if "function" in it and isinstance(it["function"], dict):
            it = it["function"]
        name = it.get("name") or it.get("tool")
        args = it.get("arguments", it.get("parameters", it.get("args", {})))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                continue
        if name in known and isinstance(args, dict):
            out.append((name, args))
    return out


def parse_text_tool_calls(text: str, known: set[str]) -> list[ToolCall]:
    if not text or not known:
        return []
    for cand in _candidates(text):
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        calls = _as_calls(obj, known)
        if calls:
            return [ToolCall(f"text_call_{i}", n, json.dumps(a)) for i, (n, a) in enumerate(calls)]
    return []


def parse_arguments(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    """Returns (args, error). Tolerates empty strings and trailing junk."""
    raw = (raw or "").strip() or "{}"
    try:
        v, _ = json.JSONDecoder().raw_decode(raw)  # ignores trailing junk after the first JSON value
    except json.JSONDecodeError:
        return None, f"arguments are not valid JSON: {raw[:200]}"
    if not isinstance(v, dict):
        return None, "arguments must be a JSON object"
    return v, None


class StreamGate:
    """Forwards streamed text to the UI unless it looks like a text-encoded tool call,
    so raw JSON from small models doesn't flash on screen."""

    def __init__(self, sink):
        self.sink = sink
        self.buf = ""
        self.decided: bool | None = None  # True = passthrough, False = suppress

    def __call__(self, chunk: str) -> None:
        if self.decided is None:
            self.buf += chunk
            head = self.buf.lstrip()
            if not head:
                return
            if head[0] in "{[":
                self.decided = False
            elif head[0] in "<`":
                if len(head) < 12:
                    return  # not enough yet to tell a tool-call tag/fence from normal text
                self.decided = not head.startswith(("<tool_call", "```json", "```tool"))
            else:
                self.decided = True
            if self.decided:
                self.sink(self.buf)
            return
        if self.decided:
            self.sink(chunk)

    @property
    def emitted(self) -> bool:
        """True if the text reached the UI. If False, the caller must render the final content itself."""
        return bool(self.decided)


def coerce_args(props: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Fix the obvious type slips small models make: "5" for an integer, "true" for a boolean, one value where a
    list is expected. Anything that doesn't convert cleanly is left for validation to report."""
    out = dict(args)
    for k, v in args.items():
        t = (props.get(k) or {}).get("type")
        if isinstance(v, str):
            sv = v.strip()
            if t == "integer" and re.fullmatch(r"[+-]?\d+", sv):
                out[k] = int(sv)
            elif t == "number" and re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)", sv):
                out[k] = float(sv)
            elif t == "boolean" and sv.lower() in ("true", "false", "yes", "no", "1", "0"):
                out[k] = sv.lower() in ("true", "yes", "1")
            elif t == "array" and sv:
                try:
                    parsed = json.loads(sv)
                    out[k] = parsed if isinstance(parsed, list) else [parsed]
                except ValueError:
                    out[k] = [sv]
        elif t == "array" and v is not None and not isinstance(v, list):
            out[k] = [v]
        elif t == "integer" and isinstance(v, float) and v.is_integer():
            out[k] = int(v)
    return out
