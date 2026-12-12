"""Load user-approved, self-written skills from a directory outside the package.

A skill here was drafted by Jarvis and explicitly approved by the user before it was written to disk (see the
create_skill skill). This module only loads and validates; it never writes code on its own. Each file must define
exactly one Skill subclass. Loading arbitrary Python means it runs with the user's privileges -- the approval of the
source is the security boundary, so validate_skill_source surfaces risky patterns for the user to see before approving.
"""
from __future__ import annotations

import ast
import importlib.util
import inspect
import logging
import re
from pathlib import Path

from jsonschema import Draft202012Validator, SchemaError

from jarvis.config import expand

from .base import Skill, SkillContext

log = logging.getLogger(__name__)

# Patterns worth pointing out to the user at approval time. Not a block-list (many legit skills need these);
# they are highlighted so the human reads those lines deliberately before saying yes.
RISKY_CALLS = {
    "eval": "evaluates arbitrary code", "exec": "executes arbitrary code", "compile": "compiles code",
    "__import__": "dynamic import", "system": "runs a shell command", "popen": "runs a process",
    "remove": "deletes files", "rmtree": "deletes a directory tree", "unlink": "deletes a file",
    "rmdir": "removes a directory",
}
RISKY_MODULES = {"subprocess": "runs external programs", "socket": "raw network access",
                 "ctypes": "calls into native code", "shutil": "moves/deletes files"}


def custom_dir(cfg: dict) -> Path:
    return expand(cfg.get("self_extend", {}).get("dir", "~/.jarvis/skills"))


_JSON_WORDS = {"true": "True", "false": "False", "null": "None"}


def normalize_skill_source(src: str) -> str:
    """Fix the slips models make when they hand over a skill's code, before it's checked, shown or saved: a markdown
    code fence around it, the whole program sent with its line breaks escaped as \\n, and JSON's true/false/null
    inside the Python `parameters` dict (literal_eval and import would both reject them)."""
    import io
    import tokenize
    code = src or ""
    fenced = re.fullmatch(r"```[a-zA-Z0-9_+-]*\s*\n(.*?)\n?```", code.strip(), re.S)
    if fenced:
        code = fenced.group(1) + "\n"
    try:
        ast.parse(code)
    except SyntaxError:
        if "\n" not in code.strip() and "\\n" in code:      # one long line with escaped line breaks
            unescaped = code.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')
            try:
                ast.parse(unescaped)
                code = unescaped
            except SyntaxError:
                pass
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    loaded = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    defined = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
    defined |= {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)}
    defined |= {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    defined |= {(a.asname or a.name).split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                for a in n.names}
    fix = (set(_JSON_WORDS) & loaded) - defined
    if not fix:
        return code
    out, prev = [], None
    for tok in tokenize.generate_tokens(io.StringIO(code).readline):
        if tok.type == tokenize.NAME and tok.string in fix and not (prev and prev.string == "."):
            tok = tok._replace(string=_JSON_WORDS[tok.string])   # same length: positions stay right
        if tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT):
            prev = tok
        out.append(tok)
    return tokenize.untokenize(out)


def validate_skill_source(src: str) -> dict:
    """Structural check. Returns {ok, errors, warnings, name}. Warnings are things the user should see, not blockers."""
    out: dict = {"ok": False, "errors": [], "warnings": [], "name": None}
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        out["errors"].append(f"syntax error: {e}")
        return out

    skill_classes = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(getattr(b, "id", getattr(b, "attr", "")) == "Skill" for b in node.bases):
            skill_classes.append(node)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mod = node.module if isinstance(node, ast.ImportFrom) else (node.names[0].name if node.names else "")
            top = (mod or "").split(".")[0]
            if top in RISKY_MODULES:
                out["warnings"].append(f"imports {top} ({RISKY_MODULES[top]})")
        if isinstance(node, ast.Call):
            fn = node.func
            fname = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if fname in RISKY_CALLS:
                out["warnings"].append(f"calls {fname}() ({RISKY_CALLS[fname]})")

    if len(skill_classes) != 1:
        out["errors"].append(f"must define exactly one Skill subclass (found {len(skill_classes)})")
        return out
    cls = skill_classes[0]
    assigns = {t.id: n.value for n in cls.body if isinstance(n, ast.Assign)
               for t in n.targets if isinstance(t, ast.Name)}
    for attr in ("name", "description", "parameters"):
        if attr not in assigns:
            out["errors"].append(f"the class is missing a `{attr}` attribute")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in cls.body):
        out["errors"].append("the class needs a run(self, ...) method")
    name_node = assigns.get("name")
    if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
        out["name"] = name_node.value
        if not name_node.value.isidentifier():
            out["errors"].append("name must be a valid identifier (letters, digits, underscores)")
    elif "name" in assigns:
        out["errors"].append("name must be a plain string literal")
    try:
        params_node = assigns.get("parameters")
        if params_node is not None:
            Draft202012Validator.check_schema(ast.literal_eval(params_node))
    except (ValueError, SchemaError) as e:
        out["errors"].append(f"parameters is not a valid JSON Schema: {str(e)[:120]}")
    out["warnings"] = sorted(set(out["warnings"]))
    out["ok"] = not out["errors"]
    return out


def _load_file(path: Path, ctx: SkillContext) -> list[Skill]:
    spec = importlib.util.spec_from_file_location(f"jarvis_custom_{path.stem}", path)
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found = []
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if issubclass(obj, Skill) and obj is not Skill and obj.__module__ == module.__name__ and hasattr(obj, "name"):
            inst = obj(ctx)
            inst._custom_file = str(path)        # so the agent can quarantine it if it crashes at runtime
            found.append(inst)
    return found


def load_custom_skills(ctx: SkillContext) -> list[Skill]:
    d = custom_dir(ctx.config)
    if not d.is_dir():
        return []
    skills = []
    for path in sorted(d.glob("*.py")):
        if path.name.startswith("_"):
            continue
        try:
            skills += _load_file(path, ctx)
        except Exception as e:
            log.warning("failed to load custom skill %s: %s", path.name, e)
    return skills


def quarantine(path, reason: str = "") -> str:
    """Move a self-written skill that crashes out of the load path (prefix with `_`, into _disabled/), so it stops
    failing on every call. The file is kept so it can be looked at. -> where it went, or '' if it couldn't be moved."""
    import datetime
    import shutil
    try:
        src = Path(path)
        if not src.is_file():
            return ""
        dest_dir = src.parent / "_disabled"
        dest_dir.mkdir(exist_ok=True)
        dest = dest_dir / f"{src.stem}-{datetime.datetime.now():%Y%m%d-%H%M%S}.py"
        if reason:
            try:
                src.write_text(f"# auto-disabled: {reason}\n" + src.read_text(encoding='utf-8', errors='replace'),
                               encoding='utf-8')
            except OSError:
                pass
        shutil.move(str(src), str(dest))
        return str(dest)
    except Exception:
        log.warning("couldn't quarantine %s", path, exc_info=True)
        return ""
