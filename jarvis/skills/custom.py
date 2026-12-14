"""Load user-approved, self-written skills from a directory outside the package.

A skill here was drafted by Jarvis and explicitly approved by the user before it was written to disk (see the
create_skill skill). This module only loads and validates; it never writes code on its own. Each file must define
exactly one Skill subclass. Loading arbitrary Python means it runs with the user's privileges -- the approval of the
source is the security boundary, so validate_skill_source surfaces risky patterns for the user to see before approving.

Self-repair of these skills: one that crashes because it uses something that doesn't exist is disabled (moved to
_disabled/) instead of failing every time. At each start, a disabled one is put back by itself (once) when skills now
have what it was missing (self.run_tool, self.config...) and nothing else is missing; its code is never rewritten
without the user's yes. One that loads but would crash is named by the self-check, to be rewritten with create_skill.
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


# self-written skills that didn't load at the last start: {file name (no .py): why}. Shown by list_custom_skills and
# the health check, instead of the skill just silently missing.
LOAD_PROBLEMS: dict[str, str] = {}
# copies of Tony's OWN modules found in the skills folder at the last start and moved out of the way (file names)
SET_ASIDE: list[str] = []
COPIES_DIR = "_builtin_copies"
DISABLED_DIR = "_disabled"
# self-written skills put back at the last start: Tony had disabled them for using something a skill didn't have yet
# (self.run_tool, self.config...), and skills have it now. File names.
RESTORED: list[str] = []
# self-written skills that loaded but use self.<something> a skill doesn't have: {file name (no .py): the problem}
SUSPECT: dict[str, str] = {}
_OWN_PACKAGE = Path(__file__).resolve().parent
_RELATIVE_IMPORT = re.compile(r"^\s*from\s+\.", re.M)


def _lines(text: str) -> set[str]:
    return {ln.strip() for ln in text.splitlines() if len(ln.strip()) > 3}


def copy_of_builtin(path: Path) -> bool:
    """Is this file a copy of one of Tony's own skill modules (jarvis/skills/<same name>.py, maybe an older version)
    rather than a skill he wrote? Copies can never load from here (they use `from .base import ...`), so they only
    show up as dozens of 'broken skills'. A self-written skill that merely shares a name is left alone."""
    own = _OWN_PACKAGE / path.name
    if not own.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        mine = own.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if _RELATIVE_IMPORT.search(text):          # only works inside the package: never a self-written skill
        return True
    a, b = _lines(text), _lines(mine)
    return bool(a and b) and len(a & b) / len(a | b) >= 0.4


def _set_aside(path: Path) -> Path | None:
    dest_dir = path.parent / COPIES_DIR
    dest = dest_dir / path.name
    n = 1
    while dest.exists():
        n += 1
        dest = dest_dir / f"{path.stem}.{n}{path.suffix}"
    try:
        dest_dir.mkdir(exist_ok=True)
        path.replace(dest)
        return dest
    except OSError as e:
        log.warning("couldn't move %s aside: %s", path.name, e)
        return None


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


def _own_nodes(fn: ast.AST):
    """The nodes of a function's own body (not of functions, lambdas or classes defined inside it)."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            todo.extend(ast.iter_child_nodes(node))


def _call_name(call: ast.Call) -> str:
    return getattr(call.func, "id", None) or getattr(call.func, "attr", None) or ""


def _signature_problems(run: ast.FunctionDef, params: dict) -> list[str]:
    """run()'s arguments must match `parameters`, or the call crashes (TypeError) the first time it's used."""
    a = run.args
    pos = a.posonlyargs + a.args
    if not pos:
        return ["run() must take self as its first argument: def run(self, ...)"]
    pos = pos[1:]
    n_def = len(a.defaults)
    no_default = [x.arg for x in (pos[:len(pos) - n_def] if n_def else pos)]
    no_default += [x.arg for x, d in zip(a.kwonlyargs, a.kw_defaults) if d is None]
    accepted = {x.arg for x in pos} | {x.arg for x in a.kwonlyargs}
    props = (params.get("properties") or {}) if isinstance(params, dict) else {}
    required = (params.get("required") or []) if isinstance(params, dict) else []
    out = []
    for p in required:
        if p not in props:
            out.append(f"'{p}' is in `required` but not in `properties`, so it can never be passed: add it to properties")
    if a.kwarg is None:
        for p in props:
            if p not in accepted:
                out.append(f"`parameters` lists '{p}' but run() has no argument called {p} (the call would crash): "
                           f"add it to run(), e.g. def run(self, {p}=...)")
    for n in no_default:
        if n not in props:
            out.append(f"run() needs '{n}' but `parameters` doesn't list it: add it to properties and required, or "
                       f"give it a default ({n}=...)")
        elif n not in required:
            out.append(f"run() argument '{n}' has no default but isn't in `required`, so the call can leave it out and "
                       f"crash: add it to required, or give it a default ({n}=...)")
    return out


def _undefined_names(tree: ast.Module) -> list[tuple[str, int]]:
    """Names the code uses but never defines, imports or gets from Python itself: each one is a NameError the first
    time that line runs (the usual 'forgot import json'). -> [(name, first line)]."""
    import builtins
    import copy
    import symtable
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(tree)):
        return []                                           # 'import *': can't tell
    bare = copy.deepcopy(tree)                              # annotations aren't run (from __future__ import
    for n in ast.walk(bare):                                # annotations): leave them out of the check
        if isinstance(n, ast.arg):
            n.annotation = None
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            n.returns = None
        elif isinstance(n, ast.AnnAssign):
            n.annotation = ast.Constant(value=None)
    try:
        top = symtable.symtable(ast.unparse(bare), "<skill>", "exec")
    except (SyntaxError, ValueError):
        return []
    known = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__",
                                  "__builtins__", "__annotations__", "__class__", "__module__", "__qualname__"}
    known |= {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}

    def declared(t) -> None:                                # 'global X' then X = ... inside a function
        known.update(s.get_name() for s in t.get_symbols() if s.is_declared_global() and s.is_assigned())
        for c in t.get_children():
            declared(c)
    declared(top)
    missing: set[str] = set()

    def visit(t) -> None:
        for s in t.get_symbols():
            if s.is_referenced() and (t is top or s.is_global()) and s.get_name() not in known:
                missing.add(s.get_name())
        for c in t.get_children():
            visit(c)
    visit(top)
    first = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id in missing:
            first[n.id] = min(first.get(n.id, n.lineno), n.lineno)
    return sorted(((k, v) for k, v in first.items()), key=lambda kv: kv[1])


_SECRETISH = re.compile(r"key|token|secret|passw|auth|bearer|credential", re.I)


def _looks_like_key(v: str) -> bool:
    v = re.sub(r"^(?:Bearer|Token|Basic|Key)\s+", "", (v or "").strip(), flags=re.I)
    return (len(v) >= 16 and not re.search(r"[\s/.:@]", v) and bool(re.search(r"\d", v))
            and bool(re.search(r"[A-Za-z]", v)))


def _secret_problems(tree: ast.Module, src: str) -> list[str]:
    """A real key/password written into the code would sit in a plain file (and was in an AI request to write it)."""
    fix = ("never put keys or passwords in the code: get it with kit.key(\"NAME\") (from jarvis.skills import kit), "
           "which asks the user privately the first time and saves it")
    try:
        from jarvis.config import SECRET_SHAPES
    except Exception:
        SECRET_SHAPES = []
    for name, pat in SECRET_SHAPES:            # (not the shapes that need words around them: they match examples)
        if name not in ("MISTRAL_API_KEY", "JARVIS_EMAIL_PASSWORD") and re.search(pat, src or ""):
            return [f"the code contains what looks like a real {name}: {fix}"]
    pairs: list[tuple[str, ast.AST]] = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                label = getattr(t, "id", None) or getattr(t, "attr", None) or ""
                if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant):
                    label = str(t.slice.value)
                pairs.append((label, n.value))
        elif isinstance(n, ast.keyword) and n.arg:
            pairs.append((n.arg, n.value))
        elif isinstance(n, ast.Dict):
            pairs += [(str(k.value), v) for k, v in zip(n.keys, n.values) if isinstance(k, ast.Constant)]
    for label, v in pairs:
        if (isinstance(v, ast.Constant) and isinstance(v.value, str) and _SECRETISH.search(label or "")
                and _looks_like_key(v.value)):
            return [f"line {v.lineno}: '{label}' is set to what looks like a real key: {fix}"]
    return []


def _hang_problems(tree: ast.Module) -> list[str]:
    """Calls that can freeze the skill (and Tony's turn) forever."""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        fname = _call_name(n)
        kws = {k.arg for k in n.keywords}
        if fname == "urlopen" and "timeout" not in kws and len(n.args) < 3:
            out.append(f"line {n.lineno}: urlopen() without a timeout can wait forever: pass timeout=20 (or use "
                       "kit.get_json / kit.get_text)")
        if any(k.arg == "timeout" and isinstance(k.value, ast.Constant) and k.value.value is None for k in n.keywords):
            out.append(f"line {n.lineno}: timeout=None can wait forever: give it a number of seconds, e.g. timeout=20")
        if isinstance(n.func, ast.Name) and n.func.id == "input":
            out.append(f"line {n.lineno}: input() waits for a keyboard Tony doesn't have in chat: take it as an "
                       "argument in `parameters`, or ask with kit.ask(question, options)")
    return out


_STARTUP_WORK = {"get", "post", "put", "patch", "delete", "request", "urlopen", "urlretrieve", "run", "Popen", "call",
                 "check_output", "system", "sleep", "open", "connect", "input", "getenv", "Client", "Session"}


def _startup_problems(tree: ast.Module) -> list[str]:
    """Code outside run() runs every time Tony starts: network, files, programs or waiting there slow or break his
    start (and the skill then vanishes), and a key read then isn't seen when it's saved later."""
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If) and "__main__" in ast.unparse(stmt.test):
            continue                                        # never runs when Tony loads it
        work = next((n for n in [stmt, *_own_nodes(stmt)]
                     if isinstance(n, ast.Call) and _call_name(n) in _STARTUP_WORK), None)
        if work is None:
            continue
        what = ast.unparse(work)[:80]
        if "environ" in what or "getenv" in what:
            return [f"line {work.lineno}: `{what}` reads a key when Tony starts, so one saved later isn't seen until "
                    "a restart: read it inside run() (kit.key(\"NAME\"))"]
        return [f"line {work.lineno}: `{what}` runs as soon as Tony starts, outside run(): move it into run() (or a "
                "helper function run() calls)"]
    return []


def _self_attr_problems(cls: ast.ClassDef) -> list[str]:
    """self.<name> that the skill never sets and a Skill doesn't have (self.run_tool once didn't exist, self.config
    was assumed): a crash the moment that line runs. Skipped for a class with other base classes (they may add it)."""
    if len(cls.bases) != 1:
        return []
    known = {n for n in dir(Skill)} | set(Skill.CTX_SHORTCUTS) | set(Skill.SELF_ALIASES) | {"ctx", "_custom_file"}
    for n in cls.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            known.add(n.name)
        elif isinstance(n, ast.Assign):
            known.update(t.id for t in n.targets if isinstance(t, ast.Name))
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            known.add(n.target.id)
    for n in ast.walk(cls):                                  # self.x = ... anywhere in the class
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, (ast.AnnAssign,
                                                                                          ast.AugAssign)) else []
        for t in targets:
            for e in ast.walk(t):
                if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id == "self":
                    known.add(e.attr)
    bad: dict[str, int] = {}
    for n in ast.walk(cls):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self" \
                and isinstance(n.ctx, ast.Load) and n.attr not in known:
            bad.setdefault(n.attr, n.lineno)
    if not bad:
        return []
    return ["uses " + ", ".join(f"self.{a} (line {ln})" for a, ln in list(bad.items())[:6]) + ", which a skill "
            "doesn't have (a crash when that line runs). Tony's services are self.ctx.config, self.ctx.memory and "
            "self.ctx.router (self.config and self.context work too); to use another of Tony's tools call "
            "self.run_tool(\"tool_name\", arg=value), e.g. self.run_tool(\"fix_problems\", action=\"fix\")"]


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
    run = next((n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "run"), None)
    if any(isinstance(n, ast.AsyncFunctionDef) and n.name == "run" for n in cls.body):
        out["errors"].append("run() must be a plain `def`, not `async def` (Tony calls it directly)")
    elif run is None:
        out["errors"].append("the class needs a run(self, ...) method")
    name_node = assigns.get("name")
    if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
        out["name"] = name_node.value
        if not name_node.value.isidentifier():
            out["errors"].append("name must be a valid identifier (letters, digits, underscores)")
    elif "name" in assigns:
        out["errors"].append("name must be a plain string literal")
    params = None
    try:
        params_node = assigns.get("parameters")
        if params_node is not None:
            params = ast.literal_eval(params_node)
            Draft202012Validator.check_schema(params)
    except (ValueError, SchemaError, TypeError, SyntaxError) as e:
        params = None
        out["errors"].append(f"parameters is not a valid JSON Schema: {str(e)[:120]}")
    out["errors"] += _self_attr_problems(cls) + _ctx_kit_problems(tree)
    if run is not None:
        if isinstance(params, dict):
            out["errors"] += _signature_problems(run, params)
        own = list(_own_nodes(run))
        if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in own):
            out["errors"].append("run() uses yield: it must return one text result, not be a generator")
        elif not any(isinstance(n, ast.Return) and n.value is not None
                     and not (isinstance(n.value, ast.Constant) and n.value.value is None) for n in own):
            out["errors"].append("run() never returns its result: end it with return \"...\" (a short text saying "
                                 "what it found or did)")
    gone = _undefined_names(tree)
    if gone:
        out["errors"].append("uses names that are never defined or imported (a crash when that line runs): "
                             + ", ".join(f"{n} (line {ln})" for n, ln in gone[:6])
                             + ". Add the missing import (e.g. import json) or fix the name")
    out["errors"] += _secret_problems(tree, src) + _hang_problems(tree) + _startup_problems(tree)
    asks_first = any(isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "risky" for t in n.targets)
                     and isinstance(n.value, ast.Constant) and n.value.value is True for n in cls.body) or any(
        isinstance(n, ast.FunctionDef) and n.name == "is_risky" for n in cls.body)
    if out["warnings"] and not asks_first:
        out["warnings"].append("it won't ask you before each run (risky isn't set)")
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
    """Every self-written skill, for a start. One that fails to load is noted (LOAD_PROBLEMS) instead of silently
    missing; one named like a built-in skill is skipped, so an old self-written stand-in can't hide a built-in that
    an update added."""
    LOAD_PROBLEMS.clear()
    SET_ASIDE.clear()
    SUSPECT.clear()
    d = custom_dir(ctx.config)
    if not d.is_dir():
        return []
    if d == _OWN_PACKAGE or _OWN_PACKAGE.parent in (d, *d.parents):
        # pointed at Tony's own code: loading (or tidying) it as self-written skills would break him
        LOAD_PROBLEMS["(skills folder)"] = (f"self_extend.dir points at my own code ({d}), not a folder for skills I "
                                            "write; set it back to ~/.jarvis/skills")
        return []
    reg = getattr(ctx, "registry", None)
    builtin = {n for n, sk in (getattr(reg, "skills", None) or {}).items() if not getattr(sk, "_custom_file", "")}
    try:
        RESTORED[:] = restore_quarantined(d)
    except Exception:
        log.warning("restoring disabled skills failed", exc_info=True)
    skills = []
    for path in sorted(d.glob("*.py")):
        if path.name.startswith("_"):
            continue
        if copy_of_builtin(path):
            if _set_aside(path):
                SET_ASIDE.append(path.name)
                continue
        try:
            found = _load_file(path, ctx)
        except Exception as e:
            log.warning("failed to load custom skill %s: %s", path.name, e)
            LOAD_PROBLEMS[path.stem] = f"{type(e).__name__}: {str(e)[:200]}{where_it_failed(e, path)}"
            continue
        if not found:
            LOAD_PROBLEMS[path.stem] = "the file has no Skill class in it"
            continue
        for sk in found:
            if sk.name in builtin:
                log.warning("custom skill %s skipped: a built-in skill has that name", sk.name)
                LOAD_PROBLEMS[path.stem] = (f"skipped: one of my built-in skills is now called '{sk.name}' (the "
                                            "built-in is used). Remove this one, or rewrite it under another name")
            else:
                skills.append(sk)
                why = _attr_suspects(path)
                if why:
                    SUSPECT[path.stem] = why
    return skills


QUARANTINE_HEAD = re.compile(r"^# auto-disabled: (?:AttributeError: (?:module '(?P<mod>[\w.]+)'|'(?P<cls>\w+)'(?: object)?)"
                             r" has no attribute '(?P<attr>\w+)'|ImportError: cannot import name '(?P<name>\w+)' from "
                             r"'(?P<frm>[\w.]+)')")
STAMP = re.compile(r"-\d{8}-\d{6}$")
RESTORE_VERSION = 3          # raised when skills gain more of what self-written ones reach for: each gets another try


def _skill_class(src: str) -> ast.ClassDef | None:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    found = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
             and any(getattr(b, "id", getattr(b, "attr", "")) == "Skill" for b in n.bases)]
    return found[0] if len(found) == 1 else None


def _ctx_has(attr: str) -> bool:
    return attr in getattr(SkillContext, "__dataclass_fields__", {}) or hasattr(SkillContext, attr)


def _module_has(mod: str, attr: str) -> bool:
    if not mod.startswith("jarvis."):              # only Tony's own modules are looked into
        return False
    try:
        return hasattr(importlib.import_module(mod), attr)
    except Exception:
        return False


def _now_there(m: re.Match) -> str:
    """The thing a disabled skill was missing, if Tony has it now ('' if not)."""
    if m.group("name"):
        return m.group("name") if _module_has(m.group("frm"), m.group("name")) else ""
    attr = m.group("attr")
    if m.group("mod"):
        return attr if _module_has(m.group("mod"), attr) else ""
    if m.group("cls") == "SkillContext":
        return attr if _ctx_has(attr) else ""
    return attr if hasattr(Skill, attr) or attr in Skill.CTX_SHORTCUTS | Skill.SELF_ALIASES else ""


def _ctx_kit_problems(tree: ast.AST) -> list[str]:
    """self.ctx.<x> that a SkillContext doesn't have, and kit.<x> that kit doesn't have: a crash when that line runs."""
    from . import kit as _kit
    uses_kit = any(isinstance(n, ast.ImportFrom) and any(a.name == "kit" and (a.asname in (None, "kit"))
                                                         for a in n.names) for n in ast.walk(tree))
    bad: dict[str, int] = {}
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)):
            continue
        v = n.value
        if isinstance(v, ast.Attribute) and v.attr == "ctx" and isinstance(v.value, ast.Name) and v.value.id == "self" \
                and not _ctx_has(n.attr):
            bad.setdefault(f"self.ctx.{n.attr}", n.lineno)
        elif uses_kit and isinstance(v, ast.Name) and v.id == "kit" and not hasattr(_kit, n.attr):
            bad.setdefault(f"kit.{n.attr}", n.lineno)
    if not bad:
        return []
    return ["uses " + ", ".join(f"{a} (line {ln})" for a, ln in list(bad.items())[:6]) + ", which doesn't exist (a "
            "crash when that line runs). self.ctx has config, memory, router, ask, registry and run_tool; kit has "
            + ", ".join(sorted(n for n in dir(_kit) if not n.startswith("_")
                               and inspect.isfunction(getattr(_kit, n))
                               and getattr(_kit, n).__module__ in (_kit.__name__, Skill.__module__)))]


def _static_problems(src: str) -> list[str]:
    cls = _skill_class(src)
    if cls is None:
        return ["no single Skill class"]
    return _self_attr_problems(cls) + _ctx_kit_problems(ast.parse(src))


def restore_quarantined(d: Path) -> list[str]:
    """Put back self-written skills that were disabled ONLY because they used something Tony didn't have then
    (self.run_tool, self.config, self.ctx.run_tool, kit.run_tool...) when he has it now and nothing else in them is
    missing. The code is the same code the user approved; nothing is rewritten. Each is put back once per
    RESTORE_VERSION: if it breaks again it stays disabled. -> the names put back."""
    out: list[str] = []
    box = d / DISABLED_DIR
    if not box.is_dir():
        return out
    for q in sorted(box.glob("*.py")):
        try:
            text = q.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        head, _, src = text.partition("\n")
        m = QUARANTINE_HEAD.match(head)
        found = _now_there(m) if m else ""
        if not found:
            continue
        stem = STAMP.sub("", q.stem)
        target = d / f"{stem}.py"
        if target.exists() or any(box.glob(f"{stem}-*.py.restored{RESTORE_VERSION}")):
            continue
        if _static_problems(src):
            continue
        try:
            target.write_text(src, encoding="utf-8")
            q.rename(q.with_name(q.name + f".restored{RESTORE_VERSION}"))
        except OSError:
            log.warning("couldn't restore %s", q, exc_info=True)
            continue
        log.info("restored self-written skill %s (it had been disabled for using %s)", stem, found)
        out.append(stem)
    return out


def disabled_skills(d: Path) -> dict[str, str]:
    """Self-written skills that are disabled now (not put back): {name: why}, the newest reason for each."""
    out: dict[str, str] = {}
    box = d / DISABLED_DIR
    if not box.is_dir():
        return out
    for q in sorted(box.glob("*.py")):
        stem = STAMP.sub("", q.stem)
        if (d / f"{stem}.py").exists():
            continue
        try:
            head = q.read_text(encoding="utf-8", errors="replace").partition("\n")[0]
        except OSError:
            continue
        out[stem] = head.removeprefix("# auto-disabled:").strip()[:200] or "disabled"
    return out


def prompt_line(cfg: dict | None) -> str:
    """For the model's context: the real state of Tony's self-written skills (so he doesn't go on asking for something
    they already have, from an old memory of a crash)."""
    try:
        d = custom_dir(cfg or {})
        files = [f.stem for f in d.glob("*.py") if not f.name.startswith("_")] if d.is_dir() else []
        off = disabled_skills(d)
    except Exception:
        return ""
    parts = ["\nMy self-written skills: they already have self.run_tool(\"tool\", arg=value) (also self.ctx.run_tool "
             "and kit.run_tool) and self.config/self.memory, so nothing needs adding for those; for a skill's real "
             "state use list_custom_skills, never an old memory."]
    if RESTORED:
        parts.append(f"Put back at this start (they work again): {', '.join(RESTORED)}.")
    if off:
        parts.append("Disabled (crashed): " + "; ".join(f"{k} ({v[:90]})" for k, v in list(off.items())[:5])
                     + ". Rewrite one with create_skill (same name, replace=true) if it's still needed.")
    bad = {k: v for k, v in {**LOAD_PROBLEMS, **SUSPECT}.items() if k in files}
    if bad:
        parts.append("Need fixing: " + "; ".join(f"{k} ({v[:90]})" for k, v in list(bad.items())[:5]) + ".")
    return " ".join(parts)


def _attr_suspects(path: Path) -> str:
    try:
        cls = _skill_class(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""
    if cls is None:
        return ""
    return "; ".join(_static_problems(path.read_text(encoding="utf-8", errors="replace")))


def where_it_failed(e: BaseException, path) -> str:
    """' (line N of the skill: <that line>)' for an error raised inside a self-written skill's file, else ''."""
    import linecache
    import os
    import traceback
    try:
        want = os.path.normcase(os.path.abspath(str(path)))
        linecache.checkcache(str(path))
        frames = [f for f in traceback.extract_tb(e.__traceback__)
                  if os.path.normcase(os.path.abspath(f.filename)) == want]
    except Exception:
        return ""
    if not frames:
        return ""
    f = frames[-1]
    return f" (line {f.lineno} of the skill: {(f.line or '').strip()[:120]})"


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
