"""Getting whole programs out of an AI model, reliably. Used by the phone-app builder (appbuilder) and the project
builder (builder).

Whole programs used to come back inside one JSON string: a single unescaped quote, a Dart `\\$` or regex `\\d`, a raw
line break, or an answer cut off at the model's output limit made it unreadable, and the same model was simply asked
again ("my AI couldn't write the code (the model didn't return usable code)"). Now:
- files come back as plain text blocks, so nothing needs escaping:  === FILE: path === ... === END FILE ===
- an answer cut off at the model's output limit is continued by the same model
- an unusable answer goes to a DIFFERENT model next, then (if the caller has one) to a smaller, simpler request
- JSON answers (models that ignore the format) are still read, leniently (raw line breaks, bad escapes)
- when nothing works, the error says what each model did
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

CODE_ROLES = ("coder", "reasoning", "writer", "chat")    # strongest first ('coder' only if one is configured)
ATTEMPTS = 4          # different models asked per request
CONTINUES = 3         # times a cut-off answer is continued by the same model
RETRY_MINUTES = (20, 60, 180)   # a build no model could write code for is tried again by itself after these waits
_sleep = time.sleep             # tests make waiting instant

FORMAT = """Answer in this exact plain-text format: NOT JSON, no explanations before or after.
{header}=== FILE: path/of/the/file.ext ===
the complete file content, exactly as it is to be saved
=== END FILE ===
One such block per file. Inside a block write the code as it is (no escaping, no markdown fences)."""

CONTINUE = ("\n\n---\nYou already began this answer, but it was cut off by the length limit. Here it is exactly, between "
            "the <<<ANSWER and ANSWER>>> lines:\n<<<ANSWER\n{text}\nANSWER>>>\n\nContinue EXACTLY where it stopped: start "
            "with the very next character, repeat nothing, add no comments. Keep the same format: finish the open file "
            "and its === END FILE === line, then any files still missing.")


class CodegenError(RuntimeError):
    """No model produced usable code. str() says what each one did."""


@dataclass
class Parsed:
    files: dict[str, str] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)     # DEPENDENCIES/KIND/... lines, or the JSON's other keys
    deleted: list[str] = field(default_factory=list)
    truncated: bool = False
    style: str = ""                                        # blocks | fenced | json | ""


def files_block(files: dict[str, str], limit: int = 60000, first: str = "") -> str:
    """Files for a prompt, in the same block format the answer uses. Whole files only (a file cut in half can't be
    returned whole); the ones named in `first` (e.g. the error text) come first; any left out are listed."""
    order = sorted(files, key=lambda p: (p not in first and p.rsplit("/", 1)[-1] not in first, p))
    out, left, used = [], [], 0
    for p in order:
        block = f"=== FILE: {p} ===\n{files[p].rstrip()}\n=== END FILE ==="
        if used + len(block) > limit and out:
            left.append(p)
            continue
        out.append(block)
        used += len(block) + 2
    if left:
        out.append("(Not shown, to save space; keep them unless a change needs them: " + ", ".join(left) + ")")
    return "\n\n".join(out)


# ---- reading an answer ---------------------------------------------------------------------------------------------

_START = re.compile(r"^[ \t>*#`]*={2,}\s*(DELETE\s+)?FILE\s*:\s*(.+?)\s*(?:={2,})?[ \t*`]*$", re.M | re.I)
_END = re.compile(r"^[ \t>*#`]*={2,}\s*END(?:\s+OF)?\s+FILE\b[^\n]*$", re.M | re.I)
_META = re.compile(r"^[ \t*#>-]*(DEPENDENCIES|PACKAGES|REQUIREMENTS|KIND|ENTRY|REMOVE[_ ]PACKAGES)[ \t*]*:[ \t*]*(.*)$",
                   re.M | re.I)
_PATH = re.compile(r"(?<![\w.-])((?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z0-9]{1,8})(?![\w/-])")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _unfence(body: str) -> str:
    lines = body.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and _FENCE.match(lines[0]):
        lines.pop(0)
        if lines and lines[-1].strip() in ("```", "~~~"):
            lines.pop()
    return "\n".join(lines) + ("\n" if lines else "")


def _meta(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in _META.findall(text):
        k = key.lower().replace(" ", "_")
        k = "dependencies" if k == "packages" else k
        v = val.strip().strip("`*").strip()
        if v.startswith("<") and v.endswith(">"):
            continue                                     # the format's own placeholder, copied: no value given
        if k in ("dependencies", "requirements", "remove_packages"):
            v = re.sub(r"\([^)]*\)|\s(?:#|--?|—)\s.*$", " ", v)        # "flask (for the server)", "x - why"
            v = [] if re.fullmatch(r"(none|nothing|-|\[\]|n/?a)?\.?", v.strip(), re.I) else \
                [x.strip().strip("'\"`[]") for x in re.split(r"[,;\s]+", v) if x.strip().strip("'\"`[]")]
        out.setdefault(k, v)
    return out


def _blocks(text: str) -> Parsed | None:
    starts = list(_START.finditer(text))
    if not starts:
        return None
    p = Parsed(style="blocks")
    outside = text[:starts[0].start()]
    for i, m in enumerate(starts):
        path = m.group(2).strip().strip("`'\"*")
        stop = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        if m.group(1):                                   # === DELETE FILE: x ===
            p.deleted.append(path)
            outside += text[m.end():stop]
            continue
        end = _END.search(text, m.end(), stop)
        body = text[m.end():end.start() if end else stop]
        if end is None and i + 1 == len(starts):
            p.truncated = True                           # the last file never got its END line
        if end is not None:
            outside += text[end.end():stop]
        p.files[path] = _unfence(body)
    p.meta = _meta(outside)
    return p


def _fenced(text: str, default_path: str = "") -> Parsed | None:
    """Markdown answers: a path on the line before a ``` block (or in its info string)."""
    lines = text.split("\n")
    p = Parsed(style="fenced")
    outside: list[str] = []
    i, unnamed = 0, []
    while i < len(lines):
        m = _FENCE.match(lines[i])
        if not m:
            outside.append(lines[i])
            i += 1
            continue
        info = lines[i].strip()[3:]
        found = _PATH.search(info)
        path = found.group(1) if found else ""
        if not path:
            for back in range(len(outside) - 1, max(-1, len(outside) - 3), -1):
                prev = outside[back].strip()
                if prev:
                    hit = _PATH.findall(prev)
                    path = hit[-1] if hit else ""
                    break
        j, body = i + 1, []
        while j < len(lines) and lines[j].strip() not in ("```", "~~~"):
            body.append(lines[j])
            j += 1
        if j >= len(lines):
            p.truncated = True
        content = "\n".join(body) + "\n"
        if path:
            p.files[path] = content
        else:
            unnamed.append(content)
        i = j + 1
    if not p.files and default_path and len(unnamed) == 1:
        p.files[default_path] = unnamed[0]
    if not p.files:
        return None
    p.meta = _meta("\n".join(outside))
    return p


def _fix_escapes(s: str) -> str:
    """Backslashes JSON doesn't allow (a Dart '\\$', a regex '\\d', '\\u{1F600}') -> literal backslashes."""
    def one(m: re.Match) -> str:
        nxt = m.group(1)
        return m.group(0) if re.fullmatch(r'["\\/bfnrt]|u[0-9a-fA-F]{4}', nxt) else "\\\\" + nxt
    return re.sub(r'\\(u[0-9a-fA-F]{4}|.)', one, s, flags=re.S)


def _json(text: str) -> Parsed | None:
    start = text.find("{")
    if start < 0:
        return None
    dec = json.JSONDecoder(strict=False)                   # (strict=False: raw line breaks inside strings are fine)
    blob, d, cut = text[start:], None, False
    for candidate in (blob, _fix_escapes(blob)):
        try:
            d, _ = dec.raw_decode(candidate)
            break
        except ValueError as e:      # a string still open at the end, or a value expected where the text stops
            cut = cut or str(getattr(e, "msg", "")).startswith("Unterminated string") \
                or getattr(e, "pos", 0) >= len(candidate.rstrip()) - 2
    if not isinstance(d, dict):
        return Parsed(style="json", truncated=True) if cut else None
    files = d.get("files") if isinstance(d.get("files"), dict) else d.get("android_files")
    if not isinstance(files, dict):
        return Parsed(style="json", meta={k: v for k, v in d.items() if k != "files"})
    p = Parsed(style="json", files={str(k): v for k, v in files.items() if isinstance(v, str)})
    p.meta = {k: v for k, v in d.items() if k not in ("files", "android_files")}
    if "remove_packages" in p.meta:
        p.meta["remove_packages"] = list(p.meta["remove_packages"] or [])
    return p


def parse(text: str, default_path: str = "") -> Parsed:
    """An AI answer -> the files in it, in whichever shape it came (blocks, markdown, JSON)."""
    t = (text or "").replace("\r\n", "\n")
    return _blocks(t) or (_json(t) if '"files"' in t or '"android_files"' in t else None) \
        or _fenced(t, default_path) or _json(t) or Parsed(meta=_meta(t))


def _open_end(text: str, finish: str) -> bool:
    """Was the answer cut off? The provider says so ("length"); without that word, a last file with no END line."""
    if finish:
        return finish == "length"
    p = _blocks(text.replace("\r\n", "\n"))
    return bool(p and p.truncated)


# ---- asking ------------------------------------------------------------------------------------------------------

def _who(router, role: str, r) -> str:
    used = (getattr(router, "last_used", None) or {}).get(role, "") if isinstance(
        getattr(router, "last_used", None), dict) else ""
    if used:
        return used
    prov, model = getattr(r, "provider", ""), getattr(r, "model", "")
    return f"{prov}/{model}" if prov and model else ""


def _short(who: str) -> str:
    return who.split("/")[-1] if who else "a model"


def _labels(router, role: str) -> list[str]:
    return [str(getattr(b, "label", "")) for b in (getattr(router, "chains", {}) or {}).get(role) or []]


def _finish(r) -> str:
    v = getattr(r, "finish_reason", "")
    return v if isinstance(v, str) else ""


def _complete(router, role: str, prompt: str, r, who: str) -> tuple[str, bool]:
    """The whole answer: a cut-off one is continued by the same model (up to CONTINUES times)."""
    text = getattr(r, "content", "") or ""
    cut = _open_end(text, _finish(r))
    for _ in range(CONTINUES):
        if not cut or not who:
            break
        others = tuple(x for x in _labels(router, role) if x and x != who)
        # one message (not user/assistant/user): a router trimming an over-long request keeps only the last user
        # message, which must still hold the task and the answer so far
        ask_more = prompt + CONTINUE.replace("{text}", text)
        try:
            more = router.chat(role, [{"role": "user", "content": ask_more}],
                               temperature=0.2, max_wait=120, skip_local=True, exclude=others)
        except Exception as e:
            log.info("codegen: couldn't continue %s's cut-off answer: %s", who, str(e)[:120])
            break
        add = getattr(more, "content", "") or ""
        if not add.strip():
            break
        if _FENCE.match(add.split("\n", 1)[0]) and text.rstrip().split("\n")[-1:] != ["```"]:
            add = add.split("\n", 1)[1] if "\n" in add else ""      # it re-opened the code block it was inside
        # (a model that starts the open file, or everything, over again is fine: a later copy of a file wins)
        text += add
        cut = _open_end(text, _finish(more))
    return text, cut


def ask(router, prompt: str, accept: Callable[[Parsed], Any], *, fallback: str = "", roles=CODE_ROLES,
        attempts: int = ATTEMPTS, default_path: str = "", info: dict | None = None,
        say: Callable[[str], None] | None = None, temperature: float = 0.2) -> Any:
    """Ask for code until it's usable. `accept(parsed)` returns the caller's result, or a str saying why the answer
    can't be used. Each unusable answer moves on to a different model; `fallback` (a simpler request) is tried last.
    -> the accepted result (`info` gets the model, whether the fallback was used, and what went wrong on the way).
    Raises CodegenError when nothing works."""
    notes: list[str] = []
    chains = getattr(router, "chains", {}) or {}
    answered = False
    for n_prompt, p in enumerate([prompt] + ([fallback] if fallback else [])):
        if n_prompt and not answered:
            break                                           # no model answered at all: a smaller request won't help
        if n_prompt and say:
            say("Asking for a simpler version (one that fits in a single answer)…")
        tried: list[str] = []
        left = attempts
        for role in roles:
            if not chains.get(role):
                continue
            while left > 0:
                try:
                    r = router.chat(role, [{"role": "user", "content": p}], temperature=temperature, max_wait=120,
                                    skip_local=True, exclude=tuple(tried))
                except Exception as e:
                    if "no other model left" not in str(e):
                        why = getattr(e, "friendly", "") or str(e)
                        notes.append(f"{role} models: {' '.join(str(why).split())[:140]}")
                    break                                   # this role has nobody (else) left: the next role
                left -= 1
                answered = True
                who = _who(router, role, r)
                text, cut = _complete(router, role, p, r, who)
                parsed = parse(text, default_path)
                parsed.truncated = parsed.truncated or cut
                if not text.strip():
                    got: Any = "empty answer"
                elif parsed.truncated:
                    got = "answer cut off before the end"
                elif not (parsed.files or parsed.deleted or parsed.meta) and parsed.style != "json":
                    got = "no files in the answer"
                else:
                    got = accept(parsed)
                if not isinstance(got, str):
                    if info is not None:
                        info.update(model=who, fallback=bool(n_prompt), notes=notes)
                    return got
                log.info("codegen: %s gave unusable code: %s", who or role, got)
                notes.append(f"{_short(who)}: {got}")
                if who:
                    tried.append(who)
            if left <= 0:
                break
    seen = list(dict.fromkeys(notes))
    raise CodegenError("; ".join(seen)[:400] if seen else "no AI model is available for writing code right now")


# ---- when no model can write it right now ---------------------------------------------------------------------------

def why(e: Exception) -> str:
    s = str(e)
    m = re.match(r"my AI couldn't write the code \((.*)\)$", s, re.S)
    return m.group(1) if m else s


def retrying(build: Callable[[], Any], error: type, name: str, say: Callable[[str], None],
             notify: Callable[[str], None], icon: str, waits: tuple | None = None) -> Any:
    """build(), started again by itself (after each of RETRY_MINUTES) while it raises `error` (no model could write
    the code): nearly always temporary (models busy or over their limits), and nobody should have to come back
    just to restart it."""
    waits = RETRY_MINUTES if waits is None else waits
    for wait in tuple(waits) + (None,):
        try:
            return build()
        except error as e:
            if wait is None:
                raise
            at = time.strftime("%H:%M", time.localtime(time.time() + wait * 60))
            say(f"waiting to try again at {at} (no AI model could write the code just now)")
            log.info("%s: no usable code (%s); trying again at %s", name, e, at)
            notify(f"{icon} My AI models couldn't write the code for '{name}' just now ({why(e)[:250]}). I'll try "
                   f"again by myself at {at}; nothing is needed from you.")
            _sleep(wait * 60)


def gave_up_message(name: str, e: Exception, icon: str, waits: tuple | None = None) -> str:
    waits = RETRY_MINUTES if waits is None else waits
    hours = sum(waits) / 60
    span = f" over about {round(hours)} hour{'' if round(hours) == 1 else 's'}" if hours >= 1 else ""
    return (f"{icon} I couldn't get working code for '{name}' from any of my AI models after {len(waits) + 1} "
            f"tries{span}, so I've stopped for now. What they did: {why(e)[:300]}. Say 'build {name} again' and "
            f"I'll start over.")
