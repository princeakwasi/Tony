"""Role-based routing with ordered fallback: try each provider in a role's chain until one works."""
from __future__ import annotations

import logging
from typing import Any, Protocol

from .client import AssistantMessage, LLMClient

log = logging.getLogger(__name__)


class ChatBackend(Protocol):
    label: str

    def chat(self, messages, tools=None, stream_cb=None, temperature=0.3, json_mode=False) -> AssistantMessage: ...


class AllProvidersFailed(RuntimeError):
    pass


class Router:
    def __init__(self, chains: dict[str, list[ChatBackend]]):
        self.chains = chains
        self.last_used: dict[str, str] = {}

    def chat(self, role: str, messages: list[dict[str, Any]], **kwargs: Any) -> AssistantMessage:
        chain = self.chains.get(role) or []
        if not chain:
            raise AllProvidersFailed(f"no providers configured for role '{role}' (missing API keys?)")
        errors = []
        for backend in chain:
            try:
                msg = backend.chat(messages, **kwargs)
                self.last_used[role] = backend.label
                return msg
            except Exception as e:  # connection refused, rate limit, 5xx, unknown model...
                log.warning("provider %s failed for role %s: %s", backend.label, role, e)
                errors.append(f"{backend.label}: {type(e).__name__}: {e}")
        raise AllProvidersFailed("all providers failed:\n  " + "\n  ".join(errors))

    def describe(self) -> dict[str, list[str]]:
        return {role: [b.label for b in chain] for role, chain in self.chains.items()}

    def pin(self, role: str, label: str) -> bool:
        """Move the backend with this label to the front of the chain."""
        chain = self.chains.get(role, [])
        for i, b in enumerate(chain):
            if b.label == label:
                chain.insert(0, chain.pop(i))
                return True
        return False


def build_router(cfg: dict[str, Any], offline: bool = False) -> Router:
    providers = cfg["providers"]
    chains: dict[str, list[ChatBackend]] = {}
    if offline:
        for role, spec in cfg["offline"].items():
            chains[role] = [LLMClient.from_config(spec["provider"], spec["model"], providers)]
        return Router(chains)
    for role, specs in cfg["roles"].items():
        chain = []
        for spec in specs:
            client = LLMClient.from_config(spec["provider"], spec["model"], providers)
            if client is None:
                log.info("skipping %s/%s for role %s: API key not set", spec["provider"], spec["model"], role)
                continue
            chain.append(client)
        chains[role] = chain
    return Router(chains)


def build_embedder(cfg: dict[str, Any]) -> LLMClient | None:
    e = cfg.get("embeddings")
    if not e:
        return None
    return LLMClient.from_config(e["provider"], e["model"], cfg["providers"])
