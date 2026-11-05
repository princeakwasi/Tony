"""Task-success eval: does Jarvis actually ACCOMPLISH a request, end to end?

Unlike run_evals.py (which only checks the first tool chosen), this runs the full agent loop on each task and
checks the *effects*: rows written to memory/tasks/schedule, files created, the tools actually used, and what the
final answer says. Checks are short Python expressions evaluated against helpers (see _namespace).

  python evals/run_tasks.py                 # against the configured cloud chat model
  python evals/run_tasks.py --offline       # against local Ollama
  python evals/run_tasks.py --repeat 3      # run each task N times, report success rate (models are non-deterministic)
  python evals/run_tasks.py --only "add a task"

Tasks are offline-checkable (no network needed to verify success): tasks, schedule, memory, notes, reminders, files,
maths, units, contacts, expenses, planning. A task passes only when every one of its checks is true.
"""
from __future__ import annotations

import argparse
import re
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.app import build_app  # noqa: E402
from jarvis.memory.personal import personal  # noqa: E402
from jarvis.memory.schedule import schedule  # noqa: E402


def _namespace(app, answer: str, tools: list[str], ws: Path) -> dict:
    """Names available inside a task's `setup` and `checks` expressions."""
    mem, pd, sch = app.memory, personal(app.memory), schedule(app.memory)
    ns = {
        "app": app, "answer": answer, "tools": tools,
        "said": lambda *ss: all(str(s).lower() in (answer or "").lower() for s in ss),
        "said_any": lambda *ss: any(str(s).lower() in (answer or "").lower() for s in ss),
        "used": lambda *ns_: all(n in tools for n in ns_),
        "not_used": lambda *ns_: all(n not in tools for n in ns_),
        "answer": answer,
        # data accessors
        "open_tasks": lambda: pd.list_tasks("open"),
        "all_tasks": lambda: pd.list_tasks("all"),
        "task_titles": lambda: [t["title"].lower() for t in pd.list_tasks("all")],
        "facts": lambda: [f["text"] for f in mem.list_facts()],
        "fact_said": lambda s: any(str(s).lower() in f["text"].lower() for f in mem.list_facts()),
        "notes": lambda: [n["text"].lower() for n in mem.search_notes("")],
        "reminders": lambda: mem.pending_reminders(),
        "schedule_items": lambda: sch.items(),
        "schedule_titles": lambda: [i["title"].lower() for i in sch.items()],
        "contacts": lambda: pd.all_contacts(),
        "expenses_total": lambda: sum(e["amount"] for e in pd.expenses_between("0000-01-01", "9999-12-31")),
        "ws_file": lambda name: (ws / name),
        "ws_has": lambda substr: any(substr.lower() in p.read_text(errors="ignore").lower()
                                     for p in ws.rglob("*") if p.is_file()),
        "re": re,
    }
    return ns


class Result:
    def __init__(self, name: str):
        self.name, self.passed, self.failed, self.tools, self.answer, self.error = name, False, [], [], "", None


def run_task(app, task: dict, ws: Path, confirm=lambda d: True, ask=lambda q, o: "") -> Result:
    r = Result(task.get("name", task["prompt"][:40]))
    # isolate file + workspace access to the eval sandbox
    app.cfg.setdefault("files", {})["allowed_dirs"] = [str(ws)]
    app.cfg.setdefault("python", {})["workdir"] = str(ws)
    app.agent.reset()
    app.agent.learn = False
    events: list = []
    app.agent.on_event = lambda kind, d: events.append((kind, d))
    app.agent.confirm = confirm
    try:
        if task.get("setup"):
            ns = _namespace(app, "", [], ws)
            for stmt in task["setup"]:
                exec(stmt, {"__builtins__": __builtins__}, ns)
        prompts = task["prompt"] if isinstance(task["prompt"], list) else [task["prompt"]]
        answer = ""
        for p in prompts:
            answer = app.agent.run(p)
        r.answer = answer
        r.tools = [d["tool"] for kind, d in events if kind == "tool_start"]
        ns = _namespace(app, answer, r.tools, ws)
        for expr in task["checks"]:
            try:
                ok = bool(eval(expr, {"__builtins__": __builtins__}, ns))
            except Exception as e:
                ok = False
                expr = f"{expr}  -> raised {type(e).__name__}: {e}"
            if not ok:
                r.failed.append(expr)
        r.passed = not r.failed
    except Exception as e:
        r.error = f"{type(e).__name__}: {e}"
    return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--only", help="substring of a task name to run just that one")
    ap.add_argument("--repeat", type=int, default=1, help="runs per task (models vary); reports success rate")
    ap.add_argument("--verbose", action="store_true", help="show failed checks and the answer")
    ap.add_argument("--tasks", default=str(Path(__file__).with_name("tasks.yaml")))
    a = ap.parse_args()

    tasks = yaml.safe_load(open(a.tasks, encoding="utf-8"))
    if a.only:
        tasks = [t for t in tasks if a.only.lower() in t.get("name", t["prompt"][:40]).lower()]
    if not tasks:
        print("no matching tasks")
        return 1

    tmp = Path(tempfile.mkdtemp())
    app = build_app(a.config, offline=a.offline, db_path=str(tmp / "tasks.db"), learn=False,
                    confirm=lambda d: True, ask=lambda q, o: "")
    backend = (app.router.describe().get("chat") or ["(none)"])[0]
    if backend == "(none)":
        print("No chat provider available. Set GROQ_API_KEY / GEMINI_API_KEY, or use --offline with Ollama running.")
        return 1
    print(f"Task-success eval · chat={backend} · {len(tasks)} tasks × {a.repeat}\n")

    total_pass, total_runs = 0, 0
    for i, task in enumerate(tasks, 1):
        name = task.get("name", task["prompt"][:40])
        wins = 0
        last: Result | None = None
        for _ in range(a.repeat):
            ws = tmp / f"ws_{i}_{total_runs}"
            ws.mkdir(parents=True, exist_ok=True)
            last = run_task(app, task, ws)
            total_runs += 1
            if last.passed:
                wins += 1
                total_pass += 1
        mark = "PASS" if wins == a.repeat else "FAIL" if wins == 0 else f"{wins}/{a.repeat}"
        print(f"[{mark:>5}] {name}")
        if a.verbose and last and (last.failed or last.error):
            if last.error:
                print(f"         error: {last.error}")
            for f in last.failed:
                print(f"         unmet: {f}")
            print(f"         tools: {last.tools}")
            print(f"         answer: {last.answer[:200]}")
    print(f"\nTask success: {total_pass}/{total_runs} ({100 * total_pass / total_runs:.0f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
