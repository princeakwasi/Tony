from __future__ import annotations

import json
import random
import re
import secrets
import subprocess
import sys

import httpx

from jarvis.config import expand

from ._http import UA
from .base import Skill, SkillError
from .download import safe_name, unique


class QrCode(Skill):
    name = "qr_code"
    description = "Create a QR code image for text, a link, Wi-Fi details or contact info; saves a PNG in the workspace."
    keywords = "qr code qrcode scan barcode wifi link share"
    parameters = {
        "type": "object",
        "properties": {"content": {"type": "string"}, "filename": {"type": "string", "default": "qr.png"}},
        "required": ["content"],
    }

    def run(self, content: str, filename: str = "qr.png") -> str:
        try:
            import qrcode
        except ImportError as e:
            raise SkillError("qrcode not installed") from e
        folder = expand(self.ctx.config.get("python", {}).get("workdir", "~/jarvis-workspace"))
        folder.mkdir(parents=True, exist_ok=True)
        name = safe_name(filename)
        out = unique(folder / (name if name.lower().endswith(".png") else name + ".png"))
        qrcode.make(content).save(str(out))
        return f"Saved QR code to {out}"


class HttpRequest(Skill):
    name = "http_request"
    description = "Call a web API/URL directly (GET/POST/PUT/PATCH/DELETE) with optional JSON body and headers; returns status and body. For developers."
    keywords = "api http request endpoint json rest get post webhook curl"
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"], "default": "GET"},
            "headers": {"type": "object", "additionalProperties": {"type": "string"}},
            "json_body": {},
        },
        "required": ["url"],
    }

    def is_risky(self, args: dict) -> bool:
        return args.get("method", "GET") not in ("GET", "HEAD")

    def describe_call(self, args: dict) -> str:
        body = f" with body {json.dumps(args['json_body'])[:300]}" if args.get("json_body") is not None else ""
        return f"{args.get('method', 'GET')} {args.get('url')}{body}"

    def run(self, url: str, method: str = "GET", headers: dict | None = None, json_body=None) -> str:
        if not url.startswith(("http://", "https://")):
            raise SkillError("url must start with http:// or https://")
        try:
            r = httpx.request(method, url, headers={"User-Agent": UA, **(headers or {})},
                              json=json_body if json_body is not None else None, timeout=30, follow_redirects=True)
        except httpx.HTTPError as e:
            raise SkillError(f"request failed: {e}") from e
        ctype = r.headers.get("content-type", "")
        body = r.text
        if "json" in ctype:
            try:
                body = json.dumps(r.json(), indent=2, ensure_ascii=False)
            except ValueError:
                pass
        return f"HTTP {r.status_code} ({ctype or 'no content-type'})\n{body[:8000]}"


class RandomPick(Skill):
    name = "random_pick"
    description = "Truly random choices: flip a coin, roll dice, pick a number in a range, choose from options, or shuffle a list."
    keywords = "random coin flip toss dice roll pick choose decide shuffle number lottery"
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["coin", "dice", "number", "choose", "shuffle"]},
            "options": {"type": "array", "items": {"type": "string"}},
            "count": {"type": "integer", "minimum": 1, "maximum": 100, "default": 1},
            "sides": {"type": "integer", "minimum": 2, "maximum": 1000, "default": 6},
            "min": {"type": "integer", "default": 1},
            "max": {"type": "integer", "default": 100},
        },
        "required": ["action"],
    }

    def run(self, action: str, options: list[str] | None = None, count: int = 1, sides: int = 6, min: int = 1, max: int = 100) -> str:
        rng = secrets.SystemRandom()
        if action == "coin":
            return ", ".join(rng.choice(["heads", "tails"]) for _ in range(count))
        if action == "dice":
            rolls = [rng.randint(1, sides) for _ in range(count)]
            return f"Rolled {count}d{sides}: {rolls}" + (f" (total {sum(rolls)})" if count > 1 else "")
        if action == "number":
            if min > max:
                raise SkillError("min must be <= max")
            return ", ".join(str(rng.randint(min, max)) for _ in range(count))
        if not options:
            raise SkillError(f"'{action}' needs options")
        if action == "choose":
            if count > len(options):
                raise SkillError("count is larger than the number of options")
            return ", ".join(rng.sample(options, count))
        items = list(options)
        rng.shuffle(items)
        return ", ".join(items)


# sympy parses with eval(); this filter blocks attribute access, dunders, and statement syntax before it gets there.
_ALLOWED = re.compile(r"^[\w\s+\-*/^().,=<>!]*$")
_BANNED = re.compile(r"__|\.\s*[A-Za-z_]|\b(import|exec|eval|open|lambda|compile|globals|locals|getattr|setattr|os|sys|subprocess)\b")

SYMPY_SCRIPT = r"""
import json, sys
from sympy import *
from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application, convert_xor
a = json.loads(sys.stdin.read())
T = standard_transformations + (implicit_multiplication_application, convert_xor)
def P(s): return parse_expr(s, transformations=T)
var = Symbol(a["variable"]) if a["variable"] else None
e = a["expression"]
op = a["operation"]
if op == "solve":
    if "=" in e and "==" not in e:
        l, r = e.split("=", 1); expr = Eq(P(l), P(r))
    else:
        expr = P(e)
    syms = [var] if var else sorted(expr.free_symbols, key=str)[:1]
    res = solve(expr, *syms)
    num = [N(x, 8) for x in res] if res and any(not x.is_Rational for x in res if hasattr(x, "is_Rational")) else None
    out = {"result": str(res), "numeric": str(num) if num else None}
else:
    expr = P(e)
    x = var or (sorted(expr.free_symbols, key=str)[0] if expr.free_symbols else Symbol("x"))
    if op == "simplify": r = simplify(expr)
    elif op == "expand": r = expand(expr)
    elif op == "factor": r = factor(expr)
    elif op == "differentiate": r = diff(expr, x)
    elif op == "integrate": r = integrate(expr, x)
    elif op == "limit": r = limit(expr, x, P(a["at"] or "0"))
    elif op == "evaluate": r = N(expr, 15)
    out = {"result": str(r), "numeric": None}
print(json.dumps(out))
"""


class SolveMath(Skill):
    name = "solve_math"
    description = ("Exact symbolic maths: solve equations (x^2 - 5x + 6 = 0), simplify, expand, factor, differentiate, "
                   "integrate, limits, high-precision evaluation. Use for algebra/calculus homework instead of mental maths.")
    keywords = "solve equation algebra calculus derivative differentiate integral integrate factor simplify limit maths homework"
    parameters = {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["solve", "simplify", "expand", "factor", "differentiate", "integrate", "limit", "evaluate"]},
            "expression": {"type": "string", "description": "e.g. 'x^2 - 5x + 6 = 0' or 'sin(x)*exp(x)'"},
            "variable": {"type": "string", "default": ""},
            "at": {"type": "string", "description": "limit point, e.g. 0 or oo", "default": ""},
        },
        "required": ["operation", "expression"],
    }

    def run(self, operation: str, expression: str, variable: str = "", at: str = "") -> str:
        for s in (expression, variable, at):
            if not _ALLOWED.match(s) or _BANNED.search(s):
                raise SkillError("expression contains unsupported characters or names")
        payload = json.dumps({"operation": operation, "expression": expression, "variable": variable, "at": at})
        try:
            r = subprocess.run([sys.executable, "-I", "-c", SYMPY_SCRIPT], input=payload, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired as e:
            raise SkillError("took too long (try a simpler form)") from e
        if r.returncode:
            err = (r.stderr.strip().splitlines() or ["unknown error"])[-1]
            raise SkillError(f"couldn't {operation} that: {err[:200]}")
        out = json.loads(r.stdout)
        return f"{operation}({expression}) = {out['result']}" + (f"  ≈ {out['numeric']}" if out.get("numeric") else "")
