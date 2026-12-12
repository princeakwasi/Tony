from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys

from rich.console import Console
from rich.prompt import Confirm
from rich.table import Table

from jarvis.app import build_app
from jarvis.llm.router import AllProvidersFailed
from jarvis import channels
from jarvis.notify import desktop_notify
from jarvis.skills.reminders import fmt_due

console = Console()

HELP = """[bold]Commands[/bold]
  /model [role] [provider/model]  show routing, or pin a backend to the front of a role's chain
  /skills                         list loaded skills
  /memory                         list long-term facts
  /forget <id>                    delete a fact
  /notes                          list recent notes
  /reminders                      list upcoming reminders
  /schedule                       today's agenda and upcoming deadlines
  /plan                           today's plan and progress
  /reset                          start a new conversation (memory is kept)
  /speak                          toggle Tony speaking replies aloud
  /debug                          toggle tool/memory trace
  /help, /exit"""


class UI:
    def __init__(self, name: str = "Jarvis"):
        self.debug = False
        self.name = name

    def ask(self, question: str, options: list[str]) -> str:
        console.print(f"\n[bold cyan]{self.name} asks:[/bold cyan] {question}")
        for i, o in enumerate(options, 1):
            console.print(f"  [cyan]{i}[/cyan]. {o}")
        try:
            ans = console.input("[bold green]You:[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            return ""
        if options and ans.isdigit() and 1 <= int(ans) <= len(options):
            return options[int(ans) - 1]
        return ans

    def send_file(self, path: str, caption: str = "") -> str:
        console.print(f"\n[cyan]📎 {caption or 'File'}:[/cyan] {path}")
        return "this window (saved at " + str(path) + ")"

    def confirm(self, desc: str) -> bool:
        console.print()
        return Confirm.ask(f"[yellow]⚠ {self.name} wants to[/yellow] [bold]{desc}[/bold]. Allow?", default=False)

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
        elif self.debug and kind == "timing":
            console.print(f"[dim]  reply {d['total']:.1f}s · model {d['llm']:.1f}s x{d['llm_calls']} · tools {d['tools']:.1f}s · prep {d['prep']:.1f}s[/dim]")
        elif kind == "scheduled":
            when = d["start"].strftime("%a %d %b") + ("" if d["all_day"] else d["start"].strftime(" %H:%M"))
            console.print(f"\n[dim]📌 Noted in your schedule: {d['title']} ({d['kind']}), {when} (#{d['id']}). "
                          f"Tell me if that's wrong.[/dim]")
        elif kind == "followup" and self.debug:
            console.print(f"[dim]will ask later ({d['due']:%a %H:%M}): {d['question']}[/dim]")
        elif self.debug and kind == "learned":
            console.print(f"[dim]learned #{d['id']}: {d['fact']}[/dim]")


class TerminalOutput:
    def __init__(self, app, speaker=None):
        self.app = app
        self.speaker = speaker
        from jarvis.config import assistant_name
        self.name = assistant_name(app.cfg)

    def notify(self, text: str, alert: bool) -> None:
        console.print(f"\n[bold cyan]{self.name}:[/bold cyan] {text}")
        if alert:
            desktop_notify(self.name, text)
        if self.speaker:
            self.speaker.speak(text)

    def blog_draft(self, draft_id: int) -> None:
        from jarvis.memory.personal import personal
        p = personal(self.app.memory).get_blog_post(draft_id)
        if p:
            console.print(f"\n[bold magenta]📰 Blog draft #{draft_id}:[/bold magenta] {p['title']} "
                          f"({p.get('originality')}% original). Say 'publish draft {draft_id}' after reviewing it.")
            desktop_notify(f"{self.name}: blog draft ready", p["title"])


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
    elif cmd == "speak":
        v = app.cfg.setdefault("voice", {})
        v["speak"] = not v.get("speak")
        console.print(f"Speaking {'on' if v['speak'] else 'off'}.")
    elif cmd == "skills":
        console.print(f"[dim]{app.agent.approval.describe()}[/dim]")
        t = Table("skill", "asks?", "description", show_lines=False)
        for s in sorted(app.registry.skills.values(), key=lambda s: s.name):
            asks = "always" if app.agent.approval.needs(s.name, s, {}) else ("yes" if s.risky else "")
            t.add_row(s.name, asks, s.description)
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
    elif cmd == "plan":
        from jarvis.skills.base import SkillContext
        from jarvis.skills.planning_skills import ShowDayPlan
        console.print(ShowDayPlan(SkillContext(config=app.cfg, memory=app.memory)).run())
    elif cmd == "schedule":
        from jarvis.skills.schedule_skills import ListDeadlines, ListSchedule
        from jarvis.skills.base import SkillContext
        ctx = SkillContext(config=app.cfg, memory=app.memory)
        console.print(ListSchedule(ctx).run(range="next_7_days"))
        console.print("\n[bold]Deadlines[/bold]\n" + ListDeadlines(ctx).run(days=30))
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
        for line in app.router.stats():
            console.print(f"[dim]  {line}[/dim]")
    else:
        console.print(f"Unknown command /{cmd}. Try /help.")
    return True


def _doctor(config_path: str | None = None) -> int:
    """Diagnose why Tony can/can't reach an AI model. Checks the key file, which
    provider keys are set, and makes a tiny live call to each cloud provider."""
    from jarvis.config import load_config, load_env_file
    from jarvis.llm.client import LLMClient

    console.print("\n[bold]Tony doctor[/bold] — checking your AI setup\n")

    base = __import__("pathlib").Path("~/.jarvis").expanduser()
    env_candidates = [base / "env", base / "env.txt", base / ".env"]
    found = next((p for p in env_candidates if p.is_file()), None)
    if found:
        names = load_env_file(found)
        console.print(f"[green]OK[/green]   key file: {found}")
        if names:
            console.print(f"     loaded: {', '.join(names)}")
    else:
        console.print(f"[yellow]--[/yellow]   no key file at {base / 'env'}  (keys may still come from the system environment)")

    try:
        cfg = load_config(config_path)
    except Exception as e:
        console.print(f"[red]FAIL[/red] could not read config.yaml: {e}")
        return 1

    providers_cfg = cfg.get("providers", {})
    # pick a representative model per provider from the role chains
    model_for: dict[str, str] = {}
    params_for: dict[str, dict] = {}
    for chain in (cfg.get("roles", {}) or {}).values():
        for b in chain:
            if b.get("provider", "") not in model_for:
                model_for[b.get("provider", "")] = b.get("model", "")
                params_for[b.get("provider", "")] = b.get("params") or {}
    # test every model in the main chat line-up (e.g. both Gemini models: each has its own daily allowance)
    models_for: dict[str, list[tuple[str, dict]]] = {}
    for b in (cfg.get("roles", {}) or {}).get("chat", []) or []:
        pair = (b.get("model", ""), b.get("params") or {})
        if pair[0] not in [m for m, _ in models_for.setdefault(b.get("provider", ""), [])]:
            models_for[b.get("provider", "")].append(pair)
    for prov, model in model_for.items():
        models_for.setdefault(prov, [(model, params_for.get(prov, {}))])

    console.print("\n[bold]Providers[/bold]")
    any_ok = False
    for name, pcfg in providers_cfg.items():
        env = pcfg.get("api_key_env")
        key = os.environ.get(env) if env else None
        if env and not key:
            console.print(f"  [yellow]skip[/yellow]  {name:11} no {env} set")
            continue
        shown = f" (key {key[:6]}…{key[-4:]})" if key else " (no key needed)"
        if not model_for.get(name):
            console.print(f"  [yellow]--[/yellow]    {name:11} key present{shown}, but not used by any role")
            continue
        for model_for[name], params_for[name] in models_for.get(name, []):
            try:
                client = LLMClient(name, pcfg["base_url"], model_for[name], key, timeout=20, params=params_for.get(name))
                t0 = __import__("time").monotonic()
                msg = client.chat([{"role": "user", "content": "ping"}], temperature=0)
                secs = __import__("time").monotonic() - t0
                reply = (msg.content or "").strip().replace("\n", " ")[:40]
                console.print(f"  [green]OK[/green]    {name:11} {model_for[name]}{shown} → \"{reply}\"  ({secs:.1f}s)")
                any_ok = True
            except Exception as e:
                from jarvis.llm.client import error_detail
                detail = error_detail(e).splitlines()[0][:220]
                hint = ""
                from jarvis.config import not_a_key
                if key and not_a_key(key):
                    hint = (f"  \\[what's saved as this key isn't a key ({not_a_key(key)}): copy the real key from the "
                            f"provider's website, then run  jarvis secret {pcfg.get('api_key_env')}  and paste it]")
                elif "401" in detail or "invalid" in detail.lower() or "api key" in detail.lower():
                    hint = "  \\[this key is wrong/expired: create a fresh one]"
                elif "Connection" in detail or "connect" in detail.lower():
                    hint = "  \\[can't reach it: offline, or the service isn't running]"
                console.print(f"  [red]FAIL[/red]  {name:11} {model_for[name]}{shown}\n           {detail}{hint}")
                if "404" in detail or "does not exist" in detail or "not found" in detail.lower():
                    try:
                        from openai import OpenAI
                        oc = OpenAI(base_url=pcfg["base_url"], api_key=key or "x", timeout=20, max_retries=0)
                        ids = sorted(m.id for m in oc.models.list().data)
                        if ids:
                            console.print(f"           models your {name} key CAN use:")
                            for mid in ids[:30]:
                                console.print(f"             - {mid}")
                            # probe candidates to find a model string that actually answers a chat
                            good = ("flash", "pro", "gpt", "llama", "qwen", "gemma", "mixtral", "instruct", "chat")
                            bad = ("image", "tts", "audio", "embed", "guard", "whisper", "vision",
                                   "safeguard", "live", "aqa", "research", "computer-use", "antigravity")
                            cand = [m for m in ids
                                    if any(k in m.lower() for k in good) and not any(b in m.lower() for b in bad)]
                            # newest first (preview builds last), and try the name with and without "models/"
                            cand.sort(key=lambda m: ("preview" in m, [-int(x) if x.isdigit() else 0
                                                                      for x in __import__("re").findall(r"\d+", m)]))
                            tries: list[str] = []
                            for m in cand:
                                for form in (m.split("/", 1)[1] if m.startswith("models/") else m, m):
                                    if form not in tries:
                                        tries.append(form)
                            worked = None
                            for mid in tries[:12]:
                                try:
                                    c2 = LLMClient(name, pcfg["base_url"], mid, key, timeout=20, params={"max_tokens": 16})
                                    c2.chat([{"role": "user", "content": "ping"}], temperature=0)
                                    worked = mid
                                    break
                                except Exception as e3:
                                    console.print(f"             tried {mid}: {error_detail(e3).splitlines()[0][:90]}")
                            if worked:
                                console.print(f"           [green]>>> WORKS:[/green] set {name}'s model to  [bold]{worked}[/bold]")
                            elif not cand:
                                hint2 = (f"run: ollama pull {model_for[name]}" if name == "ollama"
                                         else "the key may be the wrong type")
                                console.print(f"           (no chat model available — {hint2})")
                            else:
                                console.print("           (none of those answered a chat — the key may be the wrong type)")
                    except Exception as e2:
                        console.print(f"           (couldn't list models: {str(e2).splitlines()[0][:80]})")

    _doctor_earning(cfg)
    console.print("")
    if any_ok:
        console.print("[green]At least one model works.[/green] Tony should answer. Start it with:  jarvis dashboard")
        return 0
    console.print("[red]No working AI model.[/red] Fix a key above (Groq is the quickest: https://console.groq.com/keys),")
    console.print("put it in ~/.jarvis/env as  GROQ_API_KEY=...  then run  jarvis doctor  again.")
    return 1


def _doctor_earning(cfg: dict) -> None:
    from jarvis.integrations.earn_check import earning_checks
    from jarvis.llm.router import free_local_memory
    free_local_memory()   # the model test loaded the local model: give the memory back

    console.print("\n[bold]Earning pipeline[/bold] (blog, sharing, AdSense)")
    style = {"OK": "green", "FAIL": "red", "TODO": "yellow", "INFO": "dim"}
    try:
        checks = earning_checks(cfg)
    except Exception as e:  # a network hiccup here must not hide the AI results above
        console.print(f"  [red]FAIL[/red]  couldn't run the checks: {type(e).__name__}: {str(e)[:120]}")
        return
    for status, label, detail in checks:
        tag = "" if status == "INFO" else status
        console.print(f"  [{style[status]}]{tag:5}[/{style[status]}] {label:9} {detail}")

    from jarvis.integrations.earn_check import email_checks
    console.print("\n[bold]Email[/bold] (Gmail)")
    try:
        for status, label, detail in email_checks(cfg):
            console.print(f"  [{style[status]}]{status:5}[/{style[status]}] {label:9} {detail}")
    except Exception as e:
        console.print(f"  [red]FAIL[/red]  email     couldn't run the check: {type(e).__name__}: {str(e)[:120]}")


def _blog_test() -> int:
    """Try saving one private test draft to Blogger; print Blogger's full answer; delete the test draft."""
    from types import SimpleNamespace

    from jarvis.config import load_config
    from jarvis.skills.base import SkillError
    from jarvis.skills.blog import blogger_edit_url, blogger_request, save_blogger_draft

    ctx = SimpleNamespace(config=load_config())
    try:
        saved = save_blogger_draft(ctx, "Tony test draft (safe to delete)", "<p>Test from Tony. Safe to delete.</p>", [])
    except SkillError as e:
        console.print("[red]Blogger refused the test draft.[/red] Its full answer:\n")
        print(str(e))
        if not ctx.config.get("blog", {}).get("post_by_email"):
            console.print("\nWorkaround: set up Blogger's 'Post using email' so Tony can save drafts by email instead.")
        return 1
    rid = saved["id"]
    if saved["via"] == "email":
        console.print("[yellow]The Blogger API refused, so the test draft was sent by email instead.[/yellow]")
        if not rid:
            console.print("It should appear under Posts > Drafts within a few minutes. Delete 'Tony test draft' there.")
            return 0
    console.print(f"[green]OK[/green] Blogger has a private test draft: {blogger_edit_url(ctx, rid)}")
    try:
        blogger_request(ctx, "DELETE", f"/posts/{rid}")
        console.print("Deleted the test draft again. Saving drafts works.")
    except SkillError as e:
        console.print(f"(couldn't delete it, remove 'Tony test draft' in Blogger yourself: {str(e)[:120]})")
    return 0


def _set_command(args: list[str]) -> int:
    from jarvis.config import set_user_setting, user_config_path

    path = user_config_path()
    if len(args) < 2:
        console.print("Usage:  jarvis set <setting> <value>     e.g.  jarvis set blog.blogger_blog_id 1234567890")
        console.print(f"Your personal settings live in {path}")
        if path.is_file():
            console.print(path.read_text(encoding="utf-8"))
        return 0 if not args else 1
    try:
        value = set_user_setting(args[0], " ".join(args[1:]))
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        return 1
    console.print(f"[green]Saved[/green] {args[0]} = {value!r}  (in {path}). Restart Tony to use it.")
    return 0


LOCAL_CHOICES = [   # (model, download, RAM needed, plain description); all support tool use in Ollama
    ("qwen2.5:3b-instruct", "1.9 GB", 6, "the small default: quickest, weakest"),
    ("phi4-mini", "2.5 GB", 8, "a bit smarter than the default at about the same speed"),
    ("qwen2.5:7b-instruct", "4.7 GB", 12, "clearly smarter and better with tools; 2-3x slower"),
    ("llama3.1:8b", "4.9 GB", 12, "similar strength to qwen2.5:7b; 2-3x slower"),
    ("qwen2.5:14b-instruct", "9.0 GB", 16, "much stronger; needs 16 GB of RAM or more"),
]


def _local_model(args: list[str]) -> int:
    """`jarvis local-model` shows the choices for the model that runs on this computer; `jarvis local-model NAME`
    downloads it with Ollama and switches Tony to it; `jarvis local-model default` goes back."""
    import shutil as _sh
    import subprocess

    from jarvis.config import load_config, set_user_setting
    try:
        import psutil
        ram = round(psutil.virtual_memory().total / 2**30)
    except Exception:
        ram = 0
    current = str(load_config().get("local_model") or "") or "qwen2.5:3b-instruct"
    if not args:
        print(f"This computer has {ram} GB of RAM and no model can run faster than its processor allows.")
        print(f"Tony's local model now: {current}\n")
        for name, size, need, what in LOCAL_CHOICES:
            fit = "fits" if not ram or ram + 1 >= need else "TOO BIG for this computer"
            print(f"  {name:22} {size:>7}  {fit:26} {what}")
        print("\nSwitch with:  jarvis local-model NAME     (downloads it first; add --remove-old to delete the previous one)")
        print("Back to the small one:  jarvis local-model default")
        return 0
    force = "--force" in args
    remove_old = "--remove-old" in args
    args = [a for a in args if a not in ("--force", "--remove-old")]
    name = args[0].strip() if args else ""
    if not name:
        print("Say which model, e.g.  jarvis local-model qwen2.5:7b-instruct")
        return 1
    if name.lower() == "default":
        set_user_setting("local_model", "")
        print("Back to the small default (qwen2.5:3b-instruct). Restart Tony to apply.")
        return 0
    need = next((n for m, _, n, _ in LOCAL_CHOICES if m == name), 0)
    if ram and need and ram + 1 < need:
        print(f"{name} needs about {need} GB of RAM; this computer has {ram} GB. It would spill onto the disk: expect")
        print("one word every few seconds, replies taking many minutes, and Tony giving up on it after 3 minutes.")
        if not force:
            print(f"Not installed. The strongest that fits is qwen2.5:7b-instruct. To install {name} anyway, add --force.")
            return 1
        print("Installing anyway because you asked (--force). Go back any time with:  jarvis local-model default")
    if not _sh.which("ollama"):
        print("Ollama isn't installed (ollama.com/download). Install it, then run this again.")
        return 1
    print(f"Downloading {name} with Ollama (this can take a while)...")
    if subprocess.call(["ollama", "pull", name]) != 0:
        print("The download failed. Check the model name and your internet, then try again.")
        return 1
    set_user_setting("local_model", name)
    if remove_old and current != name:   # only after the new one is safely downloaded and selected
        if subprocess.call(["ollama", "rm", current]) == 0:
            print(f"Removed the old model {current} (disk space freed).")
        else:
            print(f"Couldn't remove {current} (already gone?). You can try:  ollama rm {current}")
    print(f"Done. Tony's local model is now {name}. Restart Tony to apply; check with  jarvis doctor.")
    return 0


def _telegram_code() -> int:
    """`jarvis telegram-code`: check the bot token with Telegram and print the pairing code. No AI involved."""
    import json
    import secrets as _secrets

    import httpx

    from jarvis.integrations.telegram import read_state
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("No Telegram bot token is saved yet.")
        from pathlib import Path as _P
        base = _P("~/.jarvis").expanduser()
        files = sorted(f.name for f in base.glob("*") if f.is_file() and f.name.lower().startswith(("env", ".env")))
        print(f"I looked in {base} and read: {', '.join(files) or '(no env file there)'}")
        names = sorted(k for k in os.environ if k.endswith(("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")))
        print(f"Keys I can see (names only): {', '.join(names) or '(none)'}")
        print("A Telegram token looks like  7123456789:AAH...  (digits, a colon, then about 35 letters/digits).")
        print("1) In Telegram, message @BotFather, send /newbot and follow it. It gives you a token.")
        print("2) Run:  jarvis secret TELEGRAM_BOT_TOKEN   and paste the token.")
        print("3) Run this command again.")
        return 1
    try:
        r = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=20).json()
    except httpx.HTTPError as e:
        print(f"Couldn't reach Telegram ({e}). Check the internet and try again.")
        return 1
    if not r.get("ok"):
        print(f"Telegram rejected the saved token ({r.get('description', 'unknown error')}).")
        print("Copy it again from @BotFather (/mybots > your bot > API Token), then:  jarvis secret TELEGRAM_BOT_TOKEN")
        return 1
    username = r["result"].get("username", "")
    from pathlib import Path
    path = Path("~/.jarvis/telegram.json").expanduser()
    st = read_state()
    code = str(st.get("pair_code") or "")
    if not (len(code) == 6 and code.isdigit()):
        code = f"{_secrets.randbelow(10**6):06d}"
        st["pair_code"] = code
        st.setdefault("paired", [])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(st))
    print(f"Your bot:        @{username}   (https://t.me/{username})")
    print(f"Linked phones:   {len(st.get('paired') or [])}")
    print(f"Pairing code:    {code}")
    print()
    print(f"In Telegram open @{username} (your own bot, NOT BotFather), press Start, and send:   /pair {code}")
    running = False
    try:
        import psutil
        running = bool(st.get("pid")) and psutil.pid_exists(int(st["pid"]))
    except Exception:
        pass
    if not running:
        print("Tony must be running to answer: start him with the Tony icon first (if he was already running, "
              "restart him so he picks up this code).")
    return 0


def _video_offline_setup() -> int:
    """Install the offline picture model (CPU) and the offline voice, so Tony can make videos without internet."""
    import subprocess

    from jarvis.config import load_config
    print("Installing offline video tools (about 1 GB, one time)...")
    code = subprocess.call([sys.executable, "-m", "pip", "install", "--quiet", "torch", "diffusers>=0.30",
                            "transformers>=4.40", "accelerate>=0.30", "piper-tts>=1.2"])
    if code:
        print("Install failed (check your internet), then run this again.")
        return 1
    vcfg = (load_config().get("video") or {})
    model = vcfg.get("local_image_model", "SimianLuo/LCM_Dreamshaper_v7")
    print(f"Downloading the picture model {model} (about 4 GB, one time; this can take a while)...")
    code = subprocess.call([sys.executable, "-c", (
        "import torch; from diffusers import DiffusionPipeline; "
        f"DiffusionPipeline.from_pretrained({model!r}, torch_dtype=torch.float32, safety_checker=None, use_safetensors=True)")])
    if code:
        print("The model download failed; run this again to resume.")
        return 1
    from jarvis.video_maker import VideoError, piper_model
    voice = vcfg.get("offline_voice", "en_US-ryan-high")
    try:
        print(f"Downloading the offline voice {voice}...")
        piper_model(voice)
    except VideoError as e:
        print(f"Voice download failed: {e}")
        return 1
    print("Done. Tony now draws pictures and speaks on this computer whenever the internet services aren't available.")
    print("To always work offline:  jarvis set video.mode offline   (back to normal:  jarvis set video.mode auto)")
    return 0


def _edge_command(args: list[str], app: str = "edge") -> int:
    """`jarvis edge` / `jarvis chrome`: open Tony's Edge (or Chrome) window (remote control on, this computer only)
    and switch Tony to it. `jarvis edge off` puts Tony back on his private browser."""
    from jarvis.config import load_config, set_user_setting
    from jarvis.integrations.browser import BrowserError, browser_exe, debug_port_up, launch_edge, window_settings

    if args[:1] == ["off"]:
        set_user_setting("browser.mode", "private")
        print("Tony is back on his own private browser. Restart Tony to apply.")
        return 0
    bc = load_config().get("browser", {}) or {}
    name = "Chrome" if app == "chrome" else "Edge"
    if bc.get("mode") != "edge" or window_settings(bc)["app"] != app:
        set_user_setting("browser.mode", "edge")
        set_user_setting("browser.app", app)
        bc = {**bc, "mode": "edge", "app": app}
        print(f"Tony will now use your {name} window (restart Tony once to apply).")
    win = window_settings(bc)
    if debug_port_up(win["port"]):
        print(f"Tony's {name} window is already open.")
        return 0
    exe = browser_exe(app, win["exe"])
    if not exe:
        what = "Google Chrome" if app == "chrome" else "Microsoft Edge"
        file = "chrome.exe" if app == "chrome" else "msedge.exe"
        print(f"Couldn't find {what}. Set its path:  jarvis set browser.{app}_path \"C:\\...\\{file}\"")
        return 1
    try:
        launch_edge(exe, win["port"], win["profile"], "https://www.google.com", name=name)
    except BrowserError as e:
        print(f"Failed: {e}")
        return 1
    print(f"Opened Tony's {name} window. Sign in to the sites you want Tony to help with (once: they're remembered),")
    print("and use this window for your browsing. Tony can see its tabs and, with your OK, click and type in them.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from jarvis.config import load_env_file
    load_env_file()  # read ~/.jarvis/env so API keys work however Tony is launched
    try:   # settings typed into config.yaml and stashed to get past an update: keep them working
        from jarvis import updater as _upd
        _upd.migrate_stashed_configs()
    except Exception:
        pass
    from jarvis.logfile import setup_file_logging, tail
    if argv[:1] == ["logs"]:
        n = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 40
        print(tail(n))
        return 0
    setup_file_logging()
    if argv[:1] == ["google-auth"]:
        from jarvis.config import load_config
        from jarvis.integrations.google_auth import GoogleAuthError, from_config
        try:
            from_config(load_config(argv[1] if len(argv) > 1 else None)).login()
        except GoogleAuthError as e:
            console.print(f"[red]{e}[/red]")
            return 1
        return 0
    if argv[:1] == ["audit-password"]:
        from jarvis.security import run_cli
        return run_cli()
    if argv[:1] == ["secret"]:
        import getpass

        from jarvis.config import set_env_value
        if len(argv) != 2:
            console.print("Usage:  jarvis secret NAME     e.g.  jarvis secret JARVIS_EMAIL_PASSWORD  (you'll paste it hidden)")
            return 1
        from jarvis.config import guess_key_name
        guessed = guess_key_name(argv[1])
        if guessed:   # the key itself was typed where the NAME goes: save it under the right name anyway
            path = set_env_value(guessed, argv[1].strip().removeprefix("bot") if guessed == "TELEGRAM_BOT_TOKEN" else argv[1].strip())
            console.print(f"[green]Saved[/green] that as {guessed} in {path}. Restart Tony to use it.")
            console.print("[yellow]Note:[/yellow] the key was typed in the open, so it is visible on this screen. Next time type "
                          f"only the name ( jarvis secret {guessed} ) and paste the key when asked; it stays hidden.")
            return 0
        if not argv[1].replace("_", "").isalnum() or not argv[1][0].isalpha():
            console.print(f"'{argv[1][:12]}…' isn't a setting name. After 'secret' type the NAME, for example:\n"
                          "  jarvis secret GEMINI_API_KEY\n  jarvis secret GROQ_API_KEY\n  jarvis secret OPENROUTER_API_KEY\n"
                          "  jarvis secret TELEGRAM_BOT_TOKEN\nThen paste the key itself when it says 'Paste … (hidden)'.")
            return 1
        value = getpass.getpass(f"Paste {argv[1]} (hidden), then Enter: ").strip()
        if not value:
            console.print("Nothing entered; nothing saved.")
            return 1
        from jarvis.config import not_a_key
        why = not_a_key(value)
        if why and not argv[1].upper().endswith("PASSWORD"):
            console.print(f"[red]Not saved:[/red] {why}. Copy the key from the provider's website (for Gemini: "
                          "aistudio.google.com > Get API key), then run this again and paste THAT.")
            return 1
        try:
            path = set_env_value(argv[1], value)
        except ValueError as e:
            console.print(f"[red]{e}[/red]")
            return 1
        console.print(f"[green]Saved[/green] {argv[1]} in {path}. Restart Tony to use it.")
        return 0
    if argv[:2] == ["facebook-setup", "off"]:
        from jarvis.integrations.facebook_setup import disconnect
        return disconnect()
    if argv[:1] == ["facebook-setup"]:
        import getpass

        from jarvis.integrations.facebook_setup import run as fb_setup
        return fb_setup(ask=input, ask_secret=getpass.getpass, say=print)
    if argv[:1] == ["app-setup"]:
        from jarvis import appbuilder as ab
        from jarvis.config import load_config
        try:
            ab.setup(load_config())
        except ab.AppBuildError as e:
            print(f"Setup stopped: {e}\nFix that, then run  jarvis app-setup  again (finished steps are skipped).")
            return 1
        return 0
    if argv[:1] == ["app-build"]:
        from jarvis import appbuilder as ab
        if len(argv) < 3:
            print('Usage:  jarvis app-build "App Name" "what the app does, screen by screen"')
            return 1
        app = build_app()
        try:
            res = ab.build_app(argv[1], " ".join(argv[2:]), app.router, app.cfg)
        except ab.AppBuildError as e:
            print(f"Not built: {e}")
            return 1
        print(("BUILT: " + res["apk"]) if res["ok"] else ("NOT BUILT: " + res["note"]))
        print(f"Project: {res['project']}   Log: {res['log']}")
        return 0 if res["ok"] else 1
    if argv[:1] == ["local-model"]:
        return _local_model(argv[1:])
    if argv[:1] == ["telegram-code"]:
        return _telegram_code()
    if argv[:1] == ["video-offline-setup"]:
        return _video_offline_setup()
    if argv[:1] in (["edge"], ["chrome"]):
        return _edge_command(argv[1:], app=argv[0])
    if argv[:1] == ["x-setup"]:
        import getpass

        from jarvis.integrations.x_setup import run as x_setup
        return x_setup(ask_secret=getpass.getpass, say=print)
    if argv[:1] == ["blog-test"]:
        return _blog_test()
    if argv[:1] == ["set"]:
        return _set_command(argv[1:])
    if argv[:1] == ["doctor"]:
        return _doctor(argv[1] if len(argv) > 1 else None)
    if argv[:1] == ["voice"]:
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
        from jarvis.voice import run_service as voice_service, VoiceError
        app = build_app(argv[1] if len(argv) > 1 else None, confirm=channels.confirm, ask=channels.ask)
        if not app.router.chains.get("chat"):
            console.print("[red]No chat providers available.[/red] Set GROQ_API_KEY / GEMINI_API_KEY, or use --offline.")
            return 1
        try:
            return voice_service(app)
        except VoiceError as e:
            console.print(f"[red]{e}[/red]")
            return 1
    if argv[:1] == ["dashboard"]:
        if not os.environ.get("TONY_CHILD"):   # run as a supervisor so Tony can update and restart himself
            from jarvis import updater
            from jarvis.config import load_config
            try:
                auto = updater.settings(load_config(argv[1] if len(argv) > 1 else None))["auto"]
            except Exception:
                auto = True
            if auto and updater.repo_root() and shutil.which("git"):
                return updater.supervise(argv)
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
        from jarvis.integrations.web import run_service as dash_service
        app = build_app(argv[1] if len(argv) > 1 else None, confirm=channels.confirm, ask=channels.ask)
        if not app.router.chains.get("chat"):
            console.print("[red]No chat providers available.[/red] Set GROQ_API_KEY / GEMINI_API_KEY, or use --offline.")
            return 1
        return dash_service(app)
    if argv[:1] == ["telegram"]:
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
        from jarvis.integrations.telegram import run_service
        app = build_app(argv[1] if len(argv) > 1 else None, confirm=channels.confirm, ask=channels.ask)
        if not app.router.chains.get("chat"):
            console.print("[red]No chat providers available.[/red] Set GROQ_API_KEY / GEMINI_API_KEY.")
            return 1
        try:
            return run_service(app)
        except RuntimeError as e:
            console.print(f"[red]{e}[/red]")
            return 1
    if argv[:1] == ["blog-daily"]:
        from jarvis.blog_daily import main as blog_main
        return blog_main(argv[1] if len(argv) > 1 else None)
    ap = argparse.ArgumentParser(prog="jarvis", epilog="subcommands: jarvis voice | jarvis dashboard | jarvis telegram | jarvis audit-password | jarvis google-auth | jarvis blog-daily")
    ap.add_argument("--config", help="path to config.yaml")
    ap.add_argument("--offline", action="store_true", help="use only local Ollama models")
    ap.add_argument("--verbose", action="store_true", help="log LLM calls and errors")
    ap.add_argument("--telegram", action="store_true", help="also run the Telegram bot (TELEGRAM_BOT_TOKEN)")
    ap.add_argument("--dashboard", action="store_true", help="also serve the web dashboard on localhost")
    ap.add_argument("--speak", action="store_true", help="speak replies aloud (text-to-speech)")
    ap.add_argument("prompt", nargs="*", help="one-shot prompt; omit for interactive mode")
    a = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO if a.verbose else logging.ERROR, format="%(levelname)s %(name)s: %(message)s")
    from jarvis.config import assistant_name, load_config
    name = assistant_name(load_config(a.config))
    ui = UI(name)
    channels.use(ui)  # confirmations/questions from terminal turns come back to the terminal
    app = build_app(a.config, offline=a.offline, confirm=channels.confirm, on_event=ui.event, ask=channels.ask)
    if not app.router.chains.get("chat"):
        console.print("[red]No chat providers available.[/red] Set GROQ_API_KEY / GEMINI_API_KEY, or run with --offline.")
        return 1

    from jarvis.speech_out import Speaker
    if a.speak:
        app.cfg.setdefault("voice", {})["speak"] = True
    speaker = Speaker(app.cfg)

    def ask(text: str) -> None:
        console.print(f"[bold cyan]{name}:[/bold cyan] ", end="")
        answer = ""
        try:
            with app.lock:
                answer = app.agent.run(text, stream=lambda s: console.print(s, end="", markup=False, highlight=False))
        except AllProvidersFailed as e:
            console.print(f"\n[red]{e}[/red]\n[dim]Is Ollama running (`ollama serve`)? Are API keys set?[/dim]")
        console.print()
        if answer:
            speaker.speak(answer)

    if a.prompt:
        ask(" ".join(a.prompt))
        app.agent.wait_background(timeout=60)
        return 0

    from jarvis.runtime import Runtime

    outputs = [TerminalOutput(app, speaker)]
    bot = None
    if a.telegram:
        from jarvis.integrations.telegram import from_env
        try:
            bot = from_env(app)
            outputs.append(bot)
            bot.start()
            console.print(f"[dim]Telegram bot running. Pairing code: {bot.pair_code} (send '/pair {bot.pair_code}' to your bot)[/dim]")
        except RuntimeError as e:
            console.print(f"[yellow]Telegram not started: {e}[/yellow]")
    dash = None
    if a.dashboard:
        from jarvis.integrations.web import DashboardServer
        dcfg = app.cfg.get("dashboard", {})
        dash = DashboardServer(app, dcfg.get("host", "127.0.0.1"), int(dcfg.get("port", 8765)))
        dash.start()
        console.print(f"[dim]Dashboard at {dash.url}[/dim]")
    runtime = Runtime(app, outputs)
    app.say = getattr(runtime, "say", None)   # background jobs (a coloring book...) report back when they finish
    from jarvis.app import warm_up
    warm_up(app)
    runtime.start()
    console.print(f"[bold cyan]{name}[/bold cyan] ready · chat via {' → '.join(app.router.describe()['chat'])} · /help")
    greeting = app.agent.proactive.greeting()
    console.print(f"\n[bold cyan]{name}:[/bold cyan] {greeting}")
    app.agent.inject_assistant(greeting)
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
    runtime.stop()
    if dash:
        dash.stop()
    if bot:
        bot.stop()
    speaker.stop()
    from jarvis.app import close_browser
    close_browser(app)
    app.agent.end_current_session()
    console.print("[dim]Saving memory…[/dim]")
    app.agent.wait_background(timeout=30)
    return 0


if __name__ == "__main__":
    sys.exit(main())
