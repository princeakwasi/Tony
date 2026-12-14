"""Tony rewrites his own broken skills (the ones he wrote with create_skill), after the user's yes.

The self-check names a self-written skill that would crash (it uses something that doesn't exist, e.g.
self.get_recently_published) or didn't load. Instead of asking the user to have it fixed, self-repair offers to do it:
on "fix them" an AI model rewrites each one, told exactly what is wrong, what a skill really has (self.run_tool for
any of Tony's tools, self.ctx.config, kit...) and which of Tony's tools fit the job. A rewrite is installed only if it
passes every check create_skill uses, keeps the skill's name, adds nothing risky that wasn't there before, and keeps it
asking before it runs if it did. The old version is kept (create_skill's _history), so nothing is lost.
"""
from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

PROMPT = """You are fixing one of Tony's self-written skills: a Python plugin for Tony, a personal assistant.

What is wrong with it (it would crash):
{reason}

Rewrite it fixing that, and only that. Keep the skill's `name` ("{name}"), what it does, its description, its
parameters and its `risky` setting. Do not add new features.

What a skill really has (use ONLY these, Python's standard library, and the imports it already has):
- self.ctx.config (dict of settings), self.ctx.memory, self.ctx.router; self.config / self.memory / self.router are
  shortcuts for the same.
- self.run_tool("tool_name", arg=value) runs another of Tony's tools and returns its answer as TEXT. This is how a skill
  gets anything Tony can do (posts, drafts, sharing, pages, files...). Never invent helper methods on self.
- `from jarvis.skills import kit`: kit.get_json(url), kit.get_text(url), kit.post_json(url, body), kit.key("NAME_KEY"),
  kit.load(self, default), kit.save(self, data), kit.tell(text), kit.ask(question, options).
- Raise SkillError("what went wrong") (from jarvis.skills.base) for a failure the user should hear about.

Tony's tools that look relevant here (call them with self.run_tool):
{related}

All of Tony's tool names: {names}

The skill now:
=== FILE: {name}.py ===
{src}
=== END FILE ===

{format}"""


def _first_sentence(text: str, limit: int = 220) -> str:
    t = " ".join((text or "").split())
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    return (m.group(1) if m else t)[:limit]


def _related(registry, name: str, src: str, n: int = 14) -> str:
    skills = getattr(registry, "skills", {}) or {}
    words = " ".join(re.findall(r"[a-z]{3,}", re.sub(r"_", " ", f"{name} {src[:3000]}").lower()))
    picked: list = []
    try:
        picked = [s for s in registry.select(words, n) if getattr(s, "name", "") in skills]
    except Exception:
        picked = []
    named = [skills[t] for t in re.findall(r"run_(?:tool|skill)\(\s*['\"](\w+)['\"]", src) if t in skills]
    out, seen = [], set()
    for s in named + picked:
        if s.name in seen or getattr(s, "_custom_file", "") or s.name in ("ask_user", "set_model_mode", "web_search"):
            continue
        seen.add(s.name)
        props = ((getattr(s, "parameters", None) or {}).get("properties") or {})
        args = ", ".join(f"{k}" + (f"={v.get('enum')}" if isinstance(v, dict) and v.get("enum") else "")
                         for k, v in props.items())
        out.append(f"- {s.name}({args}): {_first_sentence(s.description)}")
    return "\n".join(out) or "(none found)"


def _risky_flag(src: str) -> bool:
    from jarvis.skills.custom import _skill_class
    cls = _skill_class(src)
    for n in getattr(cls, "body", []):
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "risky" for t in n.targets):
            return isinstance(n.value, ast.Constant) and n.value.value is True
    return False


def broken(cfg: dict) -> dict[str, str]:
    """Self-written skills installed now that would crash or didn't load: {name: why}. Read from the files as they
    are now (a skill rewritten since the start no longer counts)."""
    from jarvis.skills.custom import LOAD_PROBLEMS, _attr_suspects, custom_dir
    d = custom_dir(cfg or {})
    if not d.is_dir() or "(skills folder)" in LOAD_PROBLEMS:
        return {}
    out: dict[str, str] = {}
    for f in sorted(d.glob("*.py")):
        if f.name.startswith("_"):
            continue
        why = _attr_suspects(f)
        load = LOAD_PROBLEMS.get(f.stem, "")
        if not why and load and not load.startswith("skipped:"):      # a built-in took its name: not a code fault
            why = "it didn't load: " + load
        if why:
            out[f.stem] = why
    return out


def short(why: str) -> str:
    """The part of a reason a person needs (the rest is guidance for the model)."""
    return re.sub(r"\s*\(a crash when that line runs\).*", "", " ".join(why.split()))[:240]


def rewrite(ctx, name: str, why: str) -> str:
    """One skill rewritten, checked and installed. -> what was done. Raises on failure (nothing changed then)."""
    from jarvis import codegen
    from jarvis.skills.custom import custom_dir, normalize_skill_source, validate_skill_source
    from jarvis.skills.meta import CreateSkill, _missing_imports
    path: Path = custom_dir(ctx.config) / f"{name}.py"
    src = path.read_text(encoding="utf-8", errors="replace")
    before = validate_skill_source(src)
    was_risky = _risky_flag(src)
    names = ", ".join(sorted(n for n, s in (getattr(ctx.registry, "skills", {}) or {}).items()))
    prompt = PROMPT.format(reason=why, name=name, related=_related(ctx.registry, name, src), names=names, src=src,
                           format=codegen.FORMAT.format(header=""))

    def accept(parsed):
        code = parsed.files.get(f"{name}.py") or next(iter(parsed.files.values()), "")
        code = normalize_skill_source(code)
        if not code.strip():
            return "no code in the answer"
        rep = validate_skill_source(code)
        if not rep["ok"]:
            return "; ".join(rep["errors"])[:300]
        if rep["name"] != name:
            return f"it renamed the skill to {rep['name']!r}"
        missing = _missing_imports(code)
        if missing:
            return f"it imports modules that aren't installed: {', '.join(missing)}"
        new = sorted(set(rep["warnings"]) - set(before["warnings"]))
        if new:
            return "it added something risky that wasn't there before: " + "; ".join(new)
        if was_risky and not _risky_flag(code):
            return "it stopped the skill asking before it runs (risky = True was removed)"
        return {"code": code}

    got = codegen.ask(ctx.router, prompt, accept, default_path=f"{name}.py")
    out = CreateSkill(ctx).run(name=name, code=got["code"], replace=True)
    from jarvis.skills.custom import SUSPECT
    SUSPECT.pop(name, None)
    return out


def rewrite_all(ctx, which: dict[str, str]) -> str:
    """Each broken skill rewritten in turn; one that can't be fixed doesn't stop the others. Raises if none could."""
    done, failed = [], []
    for name, why in which.items():
        try:
            rewrite(ctx, name, why)
            done.append(name)
        except Exception as e:
            log.warning("couldn't rewrite skill %s: %s", name, e)
            failed.append(f"{name} ({' '.join(str(e).split())[:200]})")
    if not done:
        raise RuntimeError("couldn't rewrite " + "; ".join(failed))
    return (f"rewrote {', '.join(done)} (each checked before it was installed; the old versions are kept in my "
            "skills folder's _history)" + (f"; couldn't fix {'; '.join(failed)}" if failed else ""))
