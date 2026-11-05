"""Keep long-term memory consistent: when a newly-learned fact contradicts or updates one already stored,
replace the old one instead of keeping both. Embeddings find candidates about the same topic; the model
decides whether the new fact actually supersedes them (cheap: one call, only when candidates exist)."""
from __future__ import annotations

import logging

from .extractor import parse_json_object
from .store import MemoryStore

log = logging.getLogger(__name__)

RECONCILE_PROMPT = """You maintain a user's long-term memory. For each NEW fact, decide which, if any, of the
EXISTING facts it makes outdated or contradicts (e.g. a move, a changed job, a new preference replacing an old one).
Only mark an existing fact as superseded when the new fact genuinely replaces it -- not when both can be true at once
(e.g. "likes tea" and "likes coffee" can coexist; "lives in Accra" is replaced by "lives in Kumasi").

NEW facts:
{new}

EXISTING facts (id: text):
{existing}

Return JSON: {{"resolutions": [{{"new": "<new fact text>", "supersedes": [<existing id>, ...]}}]}}
Use [] when a new fact supersedes nothing."""


def reconcile_facts(memory: MemoryStore, router, new_facts: list[str]) -> list[dict]:
    """Store each new fact, superseding contradicted ones. Returns [{id, fact, created, replaced:[ids]}]."""
    results = []
    candidates: dict[str, list[dict]] = {}
    for f in new_facts:
        rel = memory.related_facts(f)
        if rel:
            candidates[f] = rel

    resolutions: dict[str, list[int]] = {}
    if candidates and router is not None:
        existing = {c["id"]: c["text"] for rel in candidates.values() for c in rel}
        prompt = RECONCILE_PROMPT.format(
            new="\n".join(f"- {f}" for f in candidates),
            existing="\n".join(f"{i}: {t}" for i, t in existing.items()))
        try:
            msg = router.chat("utility", [{"role": "user", "content": prompt}], temperature=0.0, json_mode=True)
            for r in (parse_json_object(msg.content) or {}).get("resolutions", []):
                if isinstance(r, dict) and r.get("new"):
                    ids = [i for i in r.get("supersedes", []) if isinstance(i, int) and i in existing]
                    if ids:
                        resolutions[r["new"].strip()] = ids
        except Exception as e:
            log.warning("fact reconciliation failed, keeping facts without superseding: %s", e)

    for f in new_facts:
        ids = resolutions.get(f.strip(), [])
        if ids:
            new_id = memory.supersede_facts(ids, f, source="auto")
            results.append({"id": new_id, "fact": f, "created": True, "replaced": ids})
        else:
            fid, created = memory.upsert_fact(f, source="auto")
            results.append({"id": fid, "fact": f, "created": created, "replaced": []})
    return results
