"""Measures first-step tool selection per chat backend.

  python evals/run_evals.py                 # every backend in the `chat` chain
  python evals/run_evals.py --offline       # local models only
  python evals/run_evals.py --only ollama/qwen2.5:3b-instruct

Reports two numbers per backend:
  selection recall -- was the expected tool among the top-k skills offered (tests our retrieval)
  choice accuracy  -- did the model call the expected tool (or correctly call none)
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.agent.parsing import parse_text_tool_calls  # noqa: E402
from jarvis.agent.prompts import SYSTEM_PROMPT, memory_block  # noqa: E402
from jarvis.app import build_app  # noqa: E402
from jarvis.llm.router import Router  # noqa: E402
from jarvis.skills.system import now_string  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--only", help="provider/model label to test")
    ap.add_argument("--selection-only", action="store_true", help="only measure skill retrieval (no LLM calls)")
    ap.add_argument("--cases", default=str(Path(__file__).with_name("cases.yaml")))
    a = ap.parse_args()

    cases = yaml.safe_load(open(a.cases, encoding="utf-8"))
    db = Path(tempfile.mkdtemp()) / "eval.db"
    app = build_app(a.config, offline=a.offline, db_path=db, learn=False)
    system = SYSTEM_PROMPT.format(name="Jarvis", now=now_string(), memory_block=memory_block([], ""), schedule_block="")
    k = app.cfg.get("agent", {}).get("top_k_skills", 5)
    selected = {c["prompt"]: app.registry.select(c["prompt"], k) for c in cases}
    recall_hits = sum(c["expected"] == "none" or c["expected"] in {s.name for s in selected[c["prompt"]]} for c in cases)
    print(f"skill selection recall@{k}: {recall_hits}/{len(cases)} (embeddings {'on' if app.embedder.available else 'OFF - keyword fallback'})")
    for c in cases:
        names = [s.name for s in selected[c["prompt"]]]
        if c["expected"] != "none" and c["expected"] not in names:
            print(f"  not offered: {c['expected']:<16} | {c['prompt'][:60]}  (got {', '.join(names)})")
    print()
    if a.selection_only:
        return 0

    backends = [b for b in app.router.chains.get("chat", []) if not a.only or b.label == a.only]
    if not backends:
        print("No backends to test (missing API keys? wrong --only label?)")
        return 1

    for b in backends:
        single = Router({"chat": [b]})
        correct, errors, t0, misses = 0, 0, time.monotonic(), []
        for c in cases:
            skills = selected[c["prompt"]]
            try:
                msg = single.chat("chat", [{"role": "system", "content": system}, {"role": "user", "content": c["prompt"]}],
                                  tools=[s.schema() for s in skills], temperature=0.0)
            except Exception as e:
                errors += 1
                misses.append(f"  ERROR {c['prompt'][:50]}: {e}"[:160])
                continue
            calls = msg.tool_calls or parse_text_tool_calls(msg.content, {s.name for s in skills})
            got = calls[0].name if calls else "none"
            if got == c["expected"]:
                correct += 1
            else:
                misses.append(f"  want {c['expected']:<14} got {got:<14} | {c['prompt'][:60]}")
        dt = time.monotonic() - t0
        print(f"{b.label}: {correct}/{len(cases)} correct ({100*correct/len(cases):.0f}%), {errors} errors, {dt/len(cases):.1f}s/case")
        print("\n".join(misses) + "\n" if misses else "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
