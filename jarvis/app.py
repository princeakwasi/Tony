"""Wires config -> router, embedder, memory, skills, agent. Shared by the CLI and evals."""
from __future__ import annotations

import json
import re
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
    from pathlib import Path
    mem_path = str(db_path or cfg["memory"]["db_path"])
    cache = None if mem_path == ":memory:" else str(Path(mem_path).expanduser().with_name("embed_cache.db"))
    embedder = Embedder(build_embedder(cfg), cache_path=cache)
    memory = MemoryStore(db_path or cfg["memory"]["db_path"], embedder)
    from jarvis import speech
    speech.set_hints(lambda: speech.memory_hints(memory))   # contacts' names etc. help Whisper spell what it hears
    ctx = SkillContext(config=cfg, memory=memory, router=router, ask=ask)
    registry = SkillRegistry.discover(ctx, embedder)
    ctx.registry = registry  # shared dataclass: now every skill can register/remove skills at runtime
    if cfg.get("self_extend", {}).get("enabled", True):
        from jarvis.skills.custom import load_custom_skills
        custom = load_custom_skills(ctx)
        if custom:
            registry.add(custom)
    from jarvis.proactive import Proactive

    proactive = Proactive(memory, config=cfg)
    agent = Agent.from_config(cfg, router, registry, memory, confirm or (lambda _: False), on_event=on_event, learn=learn,
                              context_provider=proactive.prompt_context)
    agent.proactive = proactive
    try:   # facts learned from an old, wrong explanation would keep the model repeating it
        for f in memory.list_facts():
            if re.search(r"blogger.*\b5\b.*drafts?|\b5\b.*drafts?.*(per|a|each) (day|24)", f["text"], re.I):
                memory.delete_fact(f["id"])
    except Exception:
        pass
    from jarvis.memory.cleanup import purge_invented_shifts
    purge_invented_shifts(memory)
    app = App(cfg, router, embedder, memory, registry, agent)
    ctx.app = app
    b = cfg.get("briefing") or {}
    if b.get("enabled", True) and str(b.get("time", "")).lower() == "first":
        def first_brief() -> str:
            import datetime as dt

            from jarvis.morning_brief import build_brief
            out = build_brief(SkillContext(config=cfg, memory=memory, router=router), ask_plan=True)
            memory.kv_set("brief:today", json.dumps({"date": dt.date.today().isoformat(), "text": out["text"],
                                                     "speech": out["speech"]}))
            return out["text"]
        agent.first_brief = first_brief   # skills that manage Tony's own services (Telegram) need the running app
    return app


def close_browser(app) -> None:
    """Best-effort shutdown of the private browser, if one was opened this session."""
    for s in app.registry.skills.values():
        b = getattr(getattr(s, 'ctx', None), '_browser', None)
        if b is not None:
            b.close()
            s.ctx._browser = None
            return


def warm_up(app) -> None:
    """Pre-compute skill embeddings in the background so the user's first request isn't slow
    (embedding ~125 skill descriptions through a local CPU model takes a while, once)."""
    import threading

    threading.Thread(target=app.registry.warm, daemon=True, name="warm-embeddings").start()
