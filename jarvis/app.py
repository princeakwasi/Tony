"""Wires config -> router, embedder, memory, skills, agent. Shared by the CLI and evals."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from jarvis.agent import Agent
from jarvis.config import load_config
from jarvis.llm.embed import Embedder
from jarvis.llm.router import Router, build_embedder, build_router
from jarvis.memory import MemoryStore
from jarvis.skills import SkillContext, SkillRegistry


@dataclass
class App:
    cfg: dict[str, Any]
    router: Router
    embedder: Embedder
    memory: MemoryStore
    registry: SkillRegistry
    agent: Agent
    lock: threading.RLock = field(default_factory=threading.RLock)  # one conversation turn at a time


def build_app(config_path=None, *, offline: bool = False, confirm=None, on_event=None, db_path=None, learn=True, ask=None) -> App:
    cfg = load_config(config_path)
    router = build_router(cfg, offline=offline)
    embedder = Embedder(build_embedder(cfg))
    memory = MemoryStore(db_path or cfg["memory"]["db_path"], embedder)
    registry = SkillRegistry.discover(SkillContext(config=cfg, memory=memory, router=router, ask=ask), embedder)
    from jarvis.proactive import Proactive

    proactive = Proactive(memory, config=cfg)
    agent = Agent.from_config(cfg, router, registry, memory, confirm or (lambda _: False), on_event=on_event, learn=learn,
                              context_provider=proactive.prompt_context)
    agent.proactive = proactive
    return App(cfg, router, embedder, memory, registry, agent)
