from __future__ import annotations

import argparse
import logging
import sys

from rich.console import Console
from rich.prompt import Confirm
from rich.table import Table

from jarvis.app import build_app
from jarvis.llm.router import AllProvidersFailed
from jarvis.notify import desktop_notify
from jarvis.scheduler import ReminderWatcher
from jarvis.skills.reminders import fmt_due

console = Console()

HELP = """[bold]Commands[/bold]
  /model [role] [provider/model]  show routing, or pin a backend to the front of a role's chain
  /skills                         list loaded skills
  /memory                         list long-term facts
  /forget <id>                    delete a fact
  /notes                          list recent notes
  /reminders                      list upcoming reminders
  /reset                          start a new conversation (memory is kept)
  /debug                          toggle tool/memory trace
  /help, /exit"""


class UI:
    def __init__(self):
        self.debug = False

    def confirm(self, desc: str) -> bool:
        console.print()
        return Confirm.ask(f"[yellow]⚠ Jarvis wants to[/yellow] [bold]{desc}[/bold]. Allow?", default=False)

    def event(self, kind: str, d: dict) -> None:
        if kind == "tool_start":
            console.print(f"\n[dim]→ {d['desc']}[/dim]")
        elif kind == "tool_end" and not d["ok"]:
            console.print(f"[dim red]  ✗ {d['preview'][:120]}[/dim red]")
        elif kind == "denied":
            console.print("[dim]  (declined)[/dim]")
        elif self.debug and kind == "context":
            console.print(f"[dim]skills: {', '.join(d['skills'])}[/dim]")
            for f in d["facts"]:
                console.print(f"[dim]memory: {f['text']} ({f['score']})[/dim]")
        elif self.debug and kind == "llm":
            console.print(f"[dim]step {d['step']} via {d['provider']}/{d['model']}[/dim]")
        elif self.debug and kind == "learned":
            console.print(f"[dim]learned #{d['id']}: {d['fact']}[/dim]")


def command(line: str, app, ui: UI) -> bool:
    """Handle a slash command. Returns False to exit."""
    cmd, *args = line[1:].split()
    if cmd in {"exit", "quit", "q"}:
        return False
    if cmd == "help":
        console.print(HELP)
    elif cmd == "debug":
        ui.debug = not ui.debug
        console.print(f"debug {'on' if ui.debug else 'off'}")
    elif cmd == "reset":
        app.agent.reset()
        console.print("New conversation.")
    elif cmd == "skills":
        t = Table("skill", "confirm?", "description", show_lines=False)
        for s in sorted(app.registry.skills.values(), key=lambda s: s.name):
            t.add_row(s.name, "yes" if s.risky else "", s.description)
        console.print(t)
    elif cmd == "memory":
        facts = app.memory.list_facts()
        if not facts:
            console.print("No facts stored yet.")
        for f in facts:
            console.print(f"#{f['id']} [dim]({f['source']}, {f['updated'][:10]})[/dim] {f['text']}")
    elif cmd == "forget":
        if not args or not args[0].isdigit():
            console.print("usage: /forget <id>")
        else:
            console.print("Forgotten." if app.memory.delete_fact(int(args[0])) else "No such fact.")
    elif cmd == "notes":
        for n in app.memory.search_notes(""):
            console.print(f"#{n['id']} {n['text']}")
    elif cmd == "reminders":
        rs = app.memory.pending_reminders()
        if not rs:
            console.print("No upcoming reminders.")
        for r in rs:
            console.print(f"#{r['id']} {fmt_due(r['due'])}: {r['text']}")
    elif cmd == "model":
        if len(args) == 2:
            console.print("Pinned." if app.router.pin(args[0], args[1]) else "Not in that chain. See /model.")
        for role, chain in app.router.describe().items():
            console.print(f"[bold]{role}[/bold]: {' → '.join(chain) or '(none — set API keys or use --offline)'}")
    else:
        console.print(f"Unknown command /{cmd}. Try /help.")
    return True


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["google-auth"]:
        from jarvis.config import load_config
        from jarvis.integrations.google_auth import GoogleAuthError, from_config
        try:
            from_config(load_config(argv[1] if len(argv) > 1 else None)).login()
        except GoogleAuthError as e:
            console.print(f"[red]{e}[/red]")
            return 1
        return 0
    if argv[:1] == ["blog-daily"]:
        from jarvis.blog_daily import main as blog_main
        return blog_main(argv[1] if len(argv) > 1 else None)
    ap = argparse.ArgumentParser(prog="jarvis", epilog="subcommands: jarvis google-auth | jarvis blog-daily")
    ap.add_argument("--config", help="path to config.yaml")
    ap.add_argument("--offline", action="store_true", help="use only local Ollama models")
    ap.add_argument("--verbose", action="store_true", help="log LLM calls and errors")
    ap.add_argument("prompt", nargs="*", help="one-shot prompt; omit for interactive mode")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO if a.verbose else logging.ERROR, format="%(levelname)s %(name)s: %(message)s")
    ui = UI()
    app = build_app(a.config, offline=a.offline, confirm=ui.confirm, on_event=ui.event)
    if not app.router.chains.get("chat"):
        console.print("[red]No chat providers available.[/red] Set GROQ_API_KEY / GEMINI_API_KEY, or run with --offline.")
        return 1

    def ask(text: str) -> None:
        console.print("[bold cyan]Jarvis:[/bold cyan] ", end="")
        try:
            app.agent.run(text, stream=lambda s: console.print(s, end="", markup=False, highlight=False))
        except AllProvidersFailed as e:
            console.print(f"\n[red]{e}[/red]\n[dim]Is Ollama running (`ollama serve`)? Are API keys set?[/dim]")
        console.print()

    if a.prompt:
        ask(" ".join(a.prompt))
        app.agent.wait_background(timeout=60)
        return 0

    def fire(r: dict) -> None:
        console.print(f"\n\a[bold magenta]⏰ Reminder:[/bold magenta] {r['text']}")
        desktop_notify("Jarvis reminder", r["text"])

    watcher = ReminderWatcher(app.memory, fire)
    watcher.start()
    daily = None
    blog_at = app.cfg.get("blog", {}).get("daily_draft_time")
    if blog_at:
        from jarvis.blog_daily import run_daily
        from jarvis.scheduler import DailyJob
        from jarvis.skills.base import SkillContext

        def blog_job():
            results = run_daily(SkillContext(config=app.cfg, memory=app.memory, router=app.router))
            console.print("\n[bold magenta]📰 Daily blog:[/bold magenta] " + " | ".join(results))

        daily = DailyJob(blog_at, blog_job, "~/.jarvis/blog_daily_last")
        daily.start()
    console.print(f"[bold cyan]Jarvis[/bold cyan] ready · chat via {' → '.join(app.router.describe()['chat'])} · /help")
    while True:
        try:
            line = console.input("\n[bold green]You:[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line.startswith("/"):
            if not command(line, app, ui):
                break
            continue
        try:
            ask(line)
        except KeyboardInterrupt:
            console.print("\n[dim](interrupted)[/dim]")
    watcher.stop()
    if daily:
        daily.stop()
    console.print("[dim]Saving memory…[/dim]")
    app.agent.wait_background(timeout=30)
    return 0


if __name__ == "__main__":
    sys.exit(main())
