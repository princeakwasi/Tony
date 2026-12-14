"""Self-extension: Jarvis can write a new skill for itself, but a human must approve the actual source before it is
ever saved to disk or made runnable. Approved skills live in the custom-skills directory and load on every start."""
from __future__ import annotations

import contextvars
import datetime
import difflib
import json
import os
import shutil
import threading
from pathlib import Path

from jarvis.config import expand

from .base import Skill, SkillContext, SkillError
from .custom import (LOAD_PROBLEMS, custom_dir, load_custom_skills, normalize_skill_source, validate_skill_source,
                     where_it_failed)

KEEP_VERSIONS = 10          # old versions of each self-written skill kept in <skills dir>/_history
TRY_SECONDS = 60            # the try-out call right after installing

TEMPLATE = '''from __future__ import annotations

from jarvis.skills.base import Skill, SkillError


class {cls}(Skill):
    name = "{name}"
    description = "{description}"
    keywords = "{keywords}"
    parameters = {{"type": "object", "properties": {{}}}}
    # risky = True   # uncomment if this skill does something that should ask the user first

    def run(self) -> str:
        return "not implemented yet"
'''


def _cls_name(name: str) -> str:
    return "".join(p.capitalize() for p in name.split("_")) or "CustomSkill"


def _valid_name(name: str) -> bool:
    # a plain snake_case identifier: blocks path traversal (no / or .) and leading-underscore names,
    # which load_custom_skills skips (so they'd vanish on restart)
    return bool(name) and name.isidentifier() and not name.startswith("_")


def _missing_imports(code: str) -> list[str]:
    """Top-level modules the code imports that aren't installed (so the skill would fail to load)."""
    import ast
    import importlib.util
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []  # the validator reports syntax errors
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)                 # full dotted name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods.add(node.module)
    missing = []
    for m in sorted(mods - {"__future__"}):
        if m.split(".")[0] == "__future__":
            continue
        try:
            if importlib.util.find_spec(m) is None:                 # checks the FULL path, so a bad submodule is caught
                missing.append(m)
        except ModuleNotFoundError:
            missing.append(m)                                       # e.g. `jarvis.tools` — parent exists, submodule doesn't
        except (ImportError, ValueError, AttributeError):
            missing.append(m)
    return missing


def keep_old_version(path: Path) -> Path | None:
    """Copy a self-written skill's file into _history (before it's replaced or removed), keeping the last few.
    -> the copy, or None if there was nothing to keep."""
    if not path.is_file():
        return None
    hist = path.parent / "_history"
    hist.mkdir(exist_ok=True)
    dest = hist / f"{path.stem}-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}.py"
    shutil.copy2(path, dest)
    for old in sorted(hist.glob(f"{path.stem}-*.py"))[:-KEEP_VERSIONS]:
        old.unlink(missing_ok=True)
    return dest


def try_once(skill: Skill, args: dict, path: Path, seconds: float | None = None) -> tuple[str, str]:
    """Run a freshly written skill once, the way the agent would. -> ("ok", its answer) | ("refused", its SkillError)
    | ("crash", what broke and on which line) | ("slow", "")."""
    box: dict = {}

    def go() -> None:
        try:
            box["out"] = skill.run(**args)
        except SkillError as e:
            box["refused"] = str(e)
        except BaseException as e:       # noqa: BLE001 - anything else is a bug in the new code
            box["crash"] = e
    t = threading.Thread(target=contextvars.copy_context().run, args=(go,), daemon=True, name=f"try-{skill.name}")
    t.start()
    t.join(TRY_SECONDS if seconds is None else seconds)
    if t.is_alive():
        return "slow", ""
    if "crash" in box:
        e = box["crash"]
        return "crash", f"{type(e).__name__}: {str(e)[:300]}{where_it_failed(e, path)}"
    if "refused" in box:
        return "refused", box["refused"]
    return "ok", str(box.get("out"))


class CreateSkill(Skill):
    name = "create_skill"
    description = ("Write a NEW skill for Jarvis and install it, so Jarvis gains a capability it doesn't have yet "
                   "(or, with replace=true, fix/change one of the skills you wrote before). Provide the full Python "
                   "source of one Skill subclass in `code`. Your code is checked first (mistakes come back to you to "
                   "fix), then the user approves it, then it's installed and tried once with `test_args`. Use ONLY "
                   "when the user explicitly asks you to build/add yourself a new skill or ability, or to fix one you "
                   "wrote - never just to answer a question you lack a tool for (say so, or use web_search).")
    keywords = "create add make new skill ability capability extend yourself write code teach yourself tool plugin"
    triggers = r"\bskills?\b|\babilit|\bcapabilit|\bplugin|\bteach yourself|\bextend yourself|\b(new|own|a) tool\b"
    risky = True
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "snake_case skill name"},
            "description": {"type": "string", "description": "optional one-line summary (defaults to the class's description)"},
            "code": {"type": "string", "description": (
                "complete Python module with exactly one Skill subclass, shaped like:\n"
                "from jarvis.skills.base import Skill, SkillError\nfrom jarvis.skills import kit\n"
                "class CediToUsd(Skill):\n    name = \"cedi_to_usd\"\n    description = \"Convert Ghana cedis to US dollars.\"\n"
                "    parameters = {\"type\": \"object\", \"properties\": {\"amount\": {\"type\": \"number\"}}, \"required\": [\"amount\"]}\n"
                "    def run(self, amount: float) -> str:\n        data = kit.get_json(\"https://open.er-api.com/v6/latest/GHS\")\n"
                "        return f\"{amount} GHS = {amount * data['rates']['USD']:.2f} USD\"\n"
                "Rules: `name` equals the skill name; `parameters` is a literal JSON-Schema dict and EVERY property is an "
                "argument of run() (optional ones get a default); run() returns a short str saying what it found/did; "
                "raise SkillError(\"what went wrong and how to fix it\") for problems; import everything you use; do "
                "all work inside run(), nothing at import time. Use the kit (tested, stable): kit.get_json/get_text/"
                "post_json(url, params=..., headers=...) for web APIs (time limits, retries, clear errors; requests is "
                "NOT installed), kit.key(\"NAME_API_KEY\", \"what it's for\") for any key or password (asks the user "
                "privately, saves it; NEVER write a key into the code), kit.load(self, default)/kit.save(self, data) "
                "to keep data between runs, kit.tell(text) for progress, kit.ask(question, options) to ask the user. "
                "Tony's services: self.ctx.config, self.ctx.memory, self.ctx.router (nothing else on self unless "
                "you set it). To use one of Tony's existing tools, call self.run_tool(\"tool_name\", arg=value) "
                "and don't rewrite it: e.g. empty Blogger drafts are already deleted by fix_problems "
                "(self.run_tool(\"fix_problems\", action=\"fix\")), and mixed drafts are fixed by blog_fix_drafts. "
                "Set risky = True if it sends, posts, buys, deletes or changes anything outside Tony (it then asks "
                "before each run).")},
            "replace": {"type": "boolean", "description": (
                "true to change or fix one of YOUR OWN existing self-written skills (same name). One approval; the old "
                "version is kept, and it comes back by itself if the new one fails")},
            "test_args": {"type": "string", "description": (
                "an example call to try right after installing, as JSON, e.g. {\"amount\": 100}: only for skills that just "
                "read or look things up, never ones that send, post, buy, delete or change anything. If it crashes, "
                "nothing is installed and you get the failing line to fix. Use {} for a skill without arguments")},
        },
        "required": ["name", "code"],
    }

    def _existing(self, name: str):
        """-> (the registered skill by that name or None, is it self-written?)."""
        sk = self.ctx.registry.get(name) if self.ctx.registry is not None else None
        return sk, bool(sk is not None and getattr(sk, "_custom_file", ""))

    def _check(self, name: str, code: str, replace: bool = False) -> dict:
        if not _valid_name(name):
            raise SkillError("name must be a plain snake_case identifier, e.g. track_water_intake (no dots, slashes, or leading underscore)")
        sk, mine = self._existing(name)
        on_disk = (custom_dir(self.ctx.config) / f"{name}.py").is_file()
        if replace:
            if sk is not None and not mine:
                raise SkillError(f"'{name}' is one of my built-in skills, which I can't replace: write a new skill "
                                 "under another name instead")
            if not mine and not on_disk:
                raise SkillError(f"there's no self-written skill called '{name}' to replace (list_custom_skills shows "
                                 "them); to make a new one, call create_skill without replace")
        elif sk is not None:
            if mine:
                raise SkillError(f"a skill called '{name}' already exists (one you wrote): to change or fix it, call "
                                 "create_skill again with replace=true (the old version is kept); to make a different "
                                 "one, pick another name")
            raise SkillError(f"a skill called '{name}' already exists (built in); pick another name")
        elif on_disk:
            raise SkillError(f"a self-written skill file called '{name}' already exists: call create_skill with "
                             "replace=true to change it")
        report = validate_skill_source(code)
        problems = list(report["errors"])
        missing = _missing_imports(code)
        if missing:
            problems.insert(0, f"these modules aren't installed: {', '.join(missing)}. Rewrite without them (for web "
                               "APIs use kit.get_json / httpx; for JSON use json)")
        if report["name"] and report["name"] != name:
            problems.append(f"the class's name attribute is '{report['name']}' but you passed name='{name}'; make "
                            "them match")
        if problems:
            raise SkillError("the skill code isn't valid: " + "; ".join(problems)
                             + ". Fix ALL of these and call create_skill again (the user hasn't been asked yet).")
        return report

    def precheck(self, args: dict) -> str | None:
        """Every check runs BEFORE the user is asked: they only ever see code that passes, and the mistakes go back to
        the model to fix."""
        if not self.ctx.config.get("self_extend", {}).get("enabled", True):
            return "self-extension is turned off (self_extend.enabled: false in config)"
        router = self.ctx.router
        try:
            local_only = bool(router is not None and getattr(router, "mode", "online") != "offline"
                              and router.only_local_left("chat"))
        except Exception:
            local_only = False
        if local_only:
            return ("my online AI models are all out right now, and the small laptop model left writes code that "
                    "breaks. Tell the user I'll write this skill once an online model is back (ask me again later)")
        try:
            self._check(str(args.get("name", "")), normalize_skill_source(str(args.get("code", ""))),
                        bool(args.get("replace")))
        except SkillError as e:
            return str(e)
        return None

    def is_risky(self, args: dict) -> bool:
        return True

    def describe_call(self, args: dict) -> str:
        name, code = args.get("name", "?"), normalize_skill_source(args.get("code", ""))
        try:
            report = self._check(name, code, bool(args.get("replace")))
            warn = ("\n  ⚠ this skill: " + "; ".join(report["warnings"])) if report["warnings"] else ""
        except SkillError as e:
            warn = f"\n  (validation will fail: {e})"
        path = custom_dir(self.ctx.config) / f"{name}.py" if _valid_name(str(name)) else None
        if args.get("replace") and path is not None and path.is_file():
            try:
                old = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                old = []
            diff = list(difflib.unified_diff(old, code.splitlines(), "before", "after", lineterm="", n=1))[2:]
            body = "\n".join("    " + ln for ln in diff[:60]) or "    (no change)"
            more = "\n    ..." if len(diff) > 60 else ""
            return (f"CHANGE your self-written skill '{name}' (the old version is kept and comes back by itself if "
                    f"the new one fails).{warn}\n  What changes:\n{body}{more}\n")
        body = "\n".join("    " + ln for ln in code.splitlines()[:60])
        more = "\n    ..." if code.count("\n") > 60 else ""
        return (f"install a NEW self-written skill '{name}' that runs with your privileges.{warn}\n"
                f"  Review the code:\n{body}{more}\n")

    def run(self, name: str, code: str, description: str = "", replace: bool = False,
            test_args: dict | str | None = None) -> str:
        if not self.ctx.config.get("self_extend", {}).get("enabled", True):
            raise SkillError("self-extension is turned off (self_extend.enabled: false in config)")
        code = normalize_skill_source(code)
        self._check(name, code, bool(replace))
        d = custom_dir(self.ctx.config)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.py"
        old_code = path.read_text(encoding="utf-8", errors="replace") if replace and path.is_file() else None
        kept = keep_old_version(path) if old_code is not None else None
        path.write_text(code, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

        def undo() -> str:                       # back to how it was: the old version, or no file at all
            if old_code is not None:
                path.write_text(old_code, encoding="utf-8")
                return " Your previous version is still in place and working."
            path.unlink(missing_ok=True)
            return " Nothing was installed."
        if self.ctx.registry is None:
            return f"Installed new skill '{name}' ({path}); it loads on the next start."
        ctx = SkillContext(config=self.ctx.config, memory=self.ctx.memory, router=self.ctx.router,
                           ask=self.ctx.ask, registry=self.ctx.registry)
        from .custom import _load_file
        try:
            loaded = _load_file(path, ctx)
        except Exception as e:
            raise SkillError(f"the skill failed to load: {type(e).__name__}: {e}{where_it_failed(e, path)}."
                             f"{undo()} Fix the code and call create_skill again.") from e
        if not loaded:
            raise SkillError(f"no Skill subclass loaded from the code.{undo()}")
        new = loaded[0]
        tried = ""
        if isinstance(test_args, str):
            try:
                test_args = json.loads(test_args) if test_args.strip() else {}
            except ValueError:
                test_args = None
                tried = " (Not tried: test_args wasn't a JSON object.)"
        if isinstance(test_args, dict):
            tried = self._try(new, test_args, path, undo)
        self.ctx.registry.add(loaded)
        LOAD_PROBLEMS.pop(name, None)
        from .custom import SUSPECT
        SUSPECT.pop(name, None)
        if old_code is not None:
            where = f" (the old version is kept in {kept})" if kept else ""
            return f"Updated your skill '{name}'{where}. It's in use now.{tried}"
        return (f"Installed new skill '{name}'. It's available now and will load automatically from {path} on every "
                f"start.{tried} Use it now if the user asked for something it does; tell me if you want changes (I can "
                f"rewrite it with replace=true) or 'remove skill {name}'.")

    def _try(self, new: Skill, test_args: dict, path: Path, undo) -> str:
        """The try-out call. A crash undoes the install (raises); anything else is reported with the result."""
        props = (new.parameters or {}).get("properties") or {}
        args = {k: v for k, v in test_args.items() if k in props}
        if new.is_risky(args):
            return " (Not tried: it's marked risky, so it asks before each run.)"
        try:
            from jsonschema import Draft202012Validator
            bad = [e.message for e in Draft202012Validator(new.parameters).iter_errors(args)]
        except Exception:
            bad = []
        if bad:
            return f" (Not tried: test_args don't fit its parameters: {'; '.join(bad)[:200]}.)"
        how, what = try_once(new, args, path)
        if how == "crash":
            raise SkillError(f"I tried it with {json.dumps(args)} and it crashed: {what}.{undo()} Fix that and call "
                             "create_skill again.")
        if how == "slow":
            return (f" (Tried it with {json.dumps(args)}: it was still working after {TRY_SECONDS} seconds, so it "
                    "may be slow or stuck on something.)")
        if how == "refused":
            return (f" Tried it with {json.dumps(args)}: it stopped with its own message: {what[:300]} (that's a "
                    "problem it reports itself, like a missing key, not a bug).")
        return f" Tried it with {json.dumps(args)} and it worked: {' '.join(what.split())[:300]}"


def _area(skill: Skill) -> str:
    mod = type(skill).__module__.rsplit(".", 1)[-1]
    for suf in ("_skills", "_skill"):
        mod = mod.removesuffix(suf)
    return {"file_ops": "files", "knowledge_base": "knowledge", "code_exec": "code", "time_tools": "time"}.get(
        mod, mod).replace("_", " ")


class ListSkills(Skill):
    name = "list_skills"
    description = ("How many skills Jarvis has and what it can do: every built-in and self-written skill, grouped "
                   "by area. Use for 'how many skills do you have', 'what can you do', 'list your abilities'. "
                   "Pass `area` (e.g. 'money', 'schedule') to see what each skill in that area does.")
    keywords = "skills how many abilities capabilities what can you do features tools list all help functions"
    triggers = r"\bwhat (can|could) you do\b|\b(your|list) (skills|abilities|capabilities|features)\b|\bhow many skills\b"
    parameters = {"type": "object", "properties": {
        "area": {"type": "string", "description": "optional area name to show details for"}}}

    def run(self, area: str = "") -> str:
        reg = self.ctx.registry
        if reg is None:
            raise SkillError("skill registry not available")
        groups: dict[str, list[Skill]] = {}
        for sk in reg.skills.values():
            groups.setdefault(_area(sk), []).append(sk)
        d = custom_dir(self.ctx.config)
        custom = len([f for f in d.glob("*.py") if not f.name.startswith("_")]) if d.is_dir() else 0
        if area:
            key = area.strip().lower()
            hits = {a: g for a, g in groups.items() if key in a or a in key}
            if not hits:
                raise SkillError(f"no area called '{area}'. Areas: {', '.join(sorted(groups))}")
            return "\n".join(f"{a}:\n" + "\n".join(f"- {sk.name}: {sk.description}" for sk in sorted(g, key=lambda x: x.name))
                             for a, g in sorted(hits.items()))
        lines = [f"I have {len(reg.skills)} skills in {len(groups)} areas ({custom} self-written):"]
        for a, g in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            lines.append(f"- {a} ({len(g)}): " + ", ".join(sorted(sk.name for sk in g)))
        return "\n".join(lines)


class ListCustomSkills(Skill):
    name = "list_custom_skills"
    description = ("List ONLY the self-written skills Jarvis created with create_skill. "
                   "For how many skills Jarvis has in total or what it can do, use list_skills instead.")
    keywords = "custom self written added created extensions"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from .custom import RESTORED, SUSPECT, disabled_skills
        d = custom_dir(self.ctx.config)
        files = sorted(d.glob("*.py")) if d.is_dir() else []
        files = [f for f in files if not f.name.startswith("_")]
        off = disabled_skills(d) if d.is_dir() else {}
        gone = ("\nDisabled (they crashed, so I moved them to " + str(d / "_disabled") + "):\n"
                + "\n".join(f"- {k}: {v}" for k, v in off.items())) if off else ""
        if not files:
            return ("No self-written skills yet. Ask me to create one with create_skill." + gone) if not off else \
                "No working self-written skills right now." + gone
        reg = self.ctx.registry
        lines = []
        for f in files:
            why = LOAD_PROBLEMS.get(f.stem)
            if why:
                lines.append(f"- {f.stem}  ⚠ NOT WORKING: didn't load when I started: {why}  ({f})")
            elif f.stem in SUSPECT:
                lines.append(f"- {f.stem}  ⚠ loaded, but will crash when run: {SUSPECT[f.stem]}  ({f})")
            elif reg is not None and reg.get(f.stem) is None:
                lines.append(f"- {f.stem}  ⚠ not loaded (it loads on the next start)  ({f})")
            else:
                lines.append(f"- {f.stem}  ({f})")
        tail = ("\nA broken one can be fixed with create_skill (same name, replace=true) or removed."
                if any("⚠" in ln for ln in lines) else "")
        back = (f"\nPut back at this start (they work again): {', '.join(RESTORED)}." if RESTORED else "")
        return "Self-written skills:\n" + "\n".join(lines) + tail + back + gone


class SkillToolkit(Skill):
    name = "skill_toolkit"
    description = ("Whether the skills Tony writes for himself have run_tool, config and the rest, CHECKED LIVE in the "
                   "code running now, with the version running and the state of each self-written skill. run_tool is "
                   "NOT a tool in Tony's tool list: it's what a self-written skill calls inside its code "
                   "(self.run_tool(\"fix_problems\", action=\"fix\")). Use for any question about run_tool or about "
                   "what self-written skills can use.")
    keywords = "run_tool run tool config self.config kit attribute skill code missing see self written skills can use"
    triggers = r"\brun[_ ]?tool\b|\bself\.(config|ctx)\b"
    direct = r"\brun[_ ]?tools?\b"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from . import base, kit
        from .custom import RESTORED, SUSPECT, custom_dir, disabled_skills

        def mark(ok: bool) -> str:
            return "✅" if ok else "❌ MISSING"
        checks = [("self.run_tool(\"tool\", arg=value)", hasattr(Skill, "run_tool")),
                  ("self.ctx.run_tool(...)", hasattr(SkillContext, "run_tool")),
                  ("kit.run_tool(...)", hasattr(kit, "run_tool")),
                  ("from jarvis.skills.base import run_tool", hasattr(base, "run_tool")),
                  ("self.config / self.memory / self.router", {"config", "memory", "router"} <= set(Skill.CTX_SHORTCUTS))]
        lines = [f"{mark(ok)} {what}" for what, ok in checks]
        version = ""
        try:
            from jarvis import updater
            root = updater.repo_root()
            watcher = getattr(getattr(self.ctx, "app", None), "update_watcher", None)
            running = getattr(watcher, "running", "") or (updater.head(root) if root else "")
            if running:
                version = f"Version running now: {running[:7]} ({updater.subject(root, running)})."
        except Exception:
            pass
        d = custom_dir(self.ctx.config or {})
        files = sorted(f.stem for f in d.glob("*.py") if not f.name.startswith("_")) if d.is_dir() else []
        off = disabled_skills(d) if d.is_dir() else {}
        state = [f"My self-written skills: {', '.join(files) if files else 'none installed'}."]
        if RESTORED:
            state.append(f"Put back at this start (working again): {', '.join(RESTORED)}.")
        if SUSPECT:
            state.append("Will crash when run: " + "; ".join(f"{k} ({v[:120]})" for k, v in SUSPECT.items()) + ".")
        if off:
            state.append("Disabled after crashing: " + "; ".join(f"{k} ({v[:120]})" for k, v in off.items())
                         + ". If one is still needed I rewrite it with create_skill.")
        ok = all(o for _, o in checks)
        head = ("Yes: run_tool is there, checked just now in the code I'm running. It isn't one of my tools, so it "
                "doesn't appear in my tool list: it's what the skills I write call inside their own code, e.g. "
                "self.run_tool(\"fix_problems\", action=\"fix\"). Nothing needs adding." if ok else
                "Some of it is missing in the code I'm running: I need updating (say 'update yourself').")
        return "\n".join([head] + lines + ([version] if version else []) + state)


class RemoveCustomSkill(Skill):
    name = "remove_custom_skill"
    description = "Remove a self-written skill by name (unregisters it; a copy of its code is kept in _history)."
    keywords = "remove delete custom skill uninstall self written"
    risky = True
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    def describe_call(self, args: dict) -> str:
        return f"delete the self-written skill '{args.get('name')}' and its file"

    def run(self, name: str) -> str:
        if not _valid_name(name):
            raise SkillError(f"'{name}' is not a valid skill name")
        path = custom_dir(self.ctx.config) / f"{name}.py"
        if not path.exists():
            raise SkillError(f"no self-written skill called '{name}' (use list_custom_skills)")
        kept = keep_old_version(path)
        path.unlink()
        LOAD_PROBLEMS.pop(name, None)
        if self.ctx.registry is not None:
            self.ctx.registry.remove(name)
        return f"Removed self-written skill '{name}'." + (f" (A copy of its code is kept in {kept}.)" if kept else "")


class HealthCheck(Skill):
    name = "health_check"
    description = ("Tony checks his own health right now: AI models, Google sign-in, blog drafts, Telegram, self-updates "
                   "and disk space, and reports each as OK or what needs attention.")
    keywords = "health check self check are you ok working properly diagnose status problems system check"
    direct = (r"\b(health ?check|self[- ]?check|check yourself|diagnos\w*|are you (ok|okay|working|alright|healthy)|"
              r"is (everything|all) (ok|okay|working|fine)|anything wrong with you|system (check|status))\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis.selfcheck import report, run_checks
        app = getattr(self.ctx, "app", None)
        if app is None:
            return "I can only check myself while I'm running normally (start me with the Tony icon)."
        return report(run_checks(app), only_problems=False)


class SpeedReport(Skill):
    name = "speed_report"
    description = ("Why Tony is slow: where the time went in his recent replies (thinking, AI model, tools), how much memory "
                   "the laptop has free, and any big local AI model hogging memory (which he unloads).")
    keywords = "slow speed why so slow taking long performance lag fast faster memory ram"
    direct = (r"\b(why (are|is) (you|tony|it) (so )?slow|you('re| are) (so |too )?slow|speed (check|report|test)|"
              r"why (do|does) (you|it) take (so )?long|taking (so|too) long|why so slow)\b")
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        from jarvis.llm.router import free_local_memory, ollama_loaded
        lines = []
        try:
            import psutil
            vm = psutil.virtual_memory()
            free_gb, total_gb = vm.available / 2**30, vm.total / 2**30
            lines.append(f"Memory: {free_gb:.1f} GB free of {total_gb:.0f} GB"
                         + (" (very low: everything on the laptop slows down)" if free_gb < 1.5 else
                            " (low)" if free_gb < 3 else ""))
            busy = sorted(psutil.process_iter(["name", "memory_info"]), key=lambda p: -(p.info["memory_info"].rss if p.info.get("memory_info") else 0))[:3]
            lines.append("Biggest programs: " + ", ".join(f"{p.info['name']} {p.info['memory_info'].rss / 2**30:.1f} GB" for p in busy if p.info.get("memory_info")))
        except Exception:
            pass
        big = [m for m in ollama_loaded() if "embed" not in m["name"]]
        if big:
            freed = free_local_memory()
            lines.append("A local AI model was sitting in memory: " + ", ".join(f"{m['name']} {m['gb']} GB" for m in big)
                         + (". I've unloaded it, which should speed things up." if freed else "."))
        agent = getattr(getattr(self.ctx, "app", None), "agent", None)
        recent = [t for t in list(getattr(agent, "timings", []))[-6:] if t.get("total")]
        if recent:
            lines.append("My last replies (total = AI model + tools + preparation):")
            for t in recent:
                tools = f", tools {t['tools']}s ({', '.join(t['tool_names'][:3])})" if t.get("tool_names") else ""
                lines.append(f"- {t['at']}: {t['total']}s = AI {t['llm']}s x{t['llm_calls']} ({t['model'].split('/')[-1] or '?'}"
                             f"{', thinking hard' if t.get('role') == 'reasoning' else ''}){tools}, prep {t['prep']}s")
            worst = max(recent, key=lambda t: t["total"])
            part = max(("AI model", worst["llm"]), ("tools", worst["tools"]), ("preparation", worst["prep"]), key=lambda x: x[1])
            hint = {"AI model": "the AI service was slow or busy (free allowances slow down near their limit), or a 'thinking hard' answer",
                    "tools": "a tool was slow (a web page, a big folder search, or a file)",
                    "preparation": "my lookups before answering were slow: usually low memory or the local search model loading"}[part[0]]
            lines.append(f"Slowest: {worst['total']}s, mostly {part[0]}: {hint}.")
        else:
            lines.append("No replies timed yet in this session.")
        return "\n".join(lines)
