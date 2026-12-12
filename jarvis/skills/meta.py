"""Self-extension: Jarvis can write a new skill for itself, but a human must approve the actual source before it is
ever saved to disk or made runnable. Approved skills live in the custom-skills directory and load on every start."""
from __future__ import annotations

import os

from jarvis.config import expand

from .base import Skill, SkillContext, SkillError
from .custom import custom_dir, load_custom_skills, normalize_skill_source, validate_skill_source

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


class CreateSkill(Skill):
    name = "create_skill"
    description = ("Write a NEW skill for Jarvis and install it, so Jarvis gains a capability it doesn't have yet. Provide the "
                   "full Python source of one Skill subclass in `code`. The user is shown the code and must approve it before "
                   "anything is saved or run. Use ONLY when the user explicitly asks you to build/add yourself a new skill "
                   "or ability - never just to answer a question you lack a tool for (say so, or use web_search).")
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
                "from jarvis.skills.base import Skill, SkillError\nimport httpx\n"
                "class CediToUsd(Skill):\n    name = \"cedi_to_usd\"\n    description = \"Convert Ghana cedis to US dollars.\"\n"
                "    parameters = {\"type\": \"object\", \"properties\": {\"amount\": {\"type\": \"number\"}}, \"required\": [\"amount\"]}\n"
                "    def run(self, amount: float) -> str:\n        ...\n        return \"...\"\n"
                "Rules: `name` equals the skill name; `parameters` is a literal JSON-Schema dict; run() returns a str; "
                "raise SkillError(msg) for problems; for HTTP use httpx (installed) - requests is NOT installed.")},
        },
        "required": ["name", "code"],
    }

    def _check(self, name: str, code: str) -> dict:
        if not _valid_name(name):
            raise SkillError("name must be a plain snake_case identifier, e.g. track_water_intake (no dots, slashes, or leading underscore)")
        if self.ctx.registry and name in self.ctx.registry.skills:
            raise SkillError(f"a skill called '{name}' already exists; pick another name or remove it first")
        report = validate_skill_source(code)
        missing = _missing_imports(code)
        if missing:
            raise SkillError(f"these modules aren't installed: {', '.join(missing)}. "
                             "Rewrite without them (for HTTP use httpx; for JSON use json) and call create_skill again.")
        if not report["ok"]:
            raise SkillError("the skill code isn't valid: " + "; ".join(report["errors"]) + ". Fix it and call create_skill again.")
        if report["name"] and report["name"] != name:
            raise SkillError(f"the class's name attribute is '{report['name']}' but you passed name='{name}'; make them match")
        return report

    def is_risky(self, args: dict) -> bool:
        return True

    def describe_call(self, args: dict) -> str:
        name, code = args.get("name", "?"), normalize_skill_source(args.get("code", ""))
        try:
            report = self._check(name, code)
            warn = ("\n  ⚠ this skill: " + "; ".join(report["warnings"])) if report["warnings"] else ""
        except SkillError as e:
            warn = f"\n  (validation will fail: {e})"
        body = "\n".join("    " + ln for ln in code.splitlines()[:60])
        more = "\n    ..." if code.count("\n") > 60 else ""
        return (f"install a NEW self-written skill '{name}' that runs with your privileges.{warn}\n"
                f"  Review the code:\n{body}{more}\n")

    def run(self, name: str, code: str, description: str = "") -> str:
        if not self.ctx.config.get("self_extend", {}).get("enabled", True):
            raise SkillError("self-extension is turned off (self_extend.enabled: false in config)")
        code = normalize_skill_source(code)
        self._check(name, code)
        d = custom_dir(self.ctx.config)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.py"
        if path.exists():
            raise SkillError(f"{path} already exists")
        path.write_text(code, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        if self.ctx.registry is not None:
            ctx = SkillContext(config=self.ctx.config, memory=self.ctx.memory, router=self.ctx.router,
                               ask=self.ctx.ask, registry=self.ctx.registry)
            from .custom import _load_file
            try:
                loaded = _load_file(path, ctx)
            except Exception as e:
                path.unlink(missing_ok=True)
                raise SkillError(f"the skill failed to load, so it was removed: {e}. Fix the code and try again.") from e
            if not loaded:
                path.unlink(missing_ok=True)
                raise SkillError("no Skill subclass loaded from the code; it was removed.")
            self.ctx.registry.add(loaded)
        return (f"Installed new skill '{name}'. It's available now and will load automatically from {path} on every start. "
                f"Try it, and tell me if you want changes (I can rewrite it) or 'remove skill {name}'.")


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
        d = custom_dir(self.ctx.config)
        files = sorted(d.glob("*.py")) if d.is_dir() else []
        files = [f for f in files if not f.name.startswith("_")]
        if not files:
            return "No self-written skills yet. Ask me to create one with create_skill."
        return "Self-written skills:\n" + "\n".join(f"- {f.stem}  ({f})" for f in files)


class RemoveCustomSkill(Skill):
    name = "remove_custom_skill"
    description = "Remove a self-written skill by name (deletes its file and unregisters it)."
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
        path.unlink()
        if self.ctx.registry is not None:
            self.ctx.registry.remove(name)
        return f"Removed self-written skill '{name}'."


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
