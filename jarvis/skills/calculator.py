"""Safe arithmetic evaluation via AST whitelisting (no eval of arbitrary Python)."""
from __future__ import annotations

import ast
import math
import operator

from .base import Skill, SkillError

_BIN = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {n: getattr(math, n) for n in ("sqrt", "log", "log10", "log2", "exp", "sin", "cos", "tan", "asin", "acos", "atan", "floor", "ceil", "factorial", "radians", "degrees")}
_FUNCS.update(abs=abs, round=round, min=min, max=max)
_CONSTS = {"pi": math.pi, "e": math.e}


def safe_eval(expr: str) -> float | int:
    def ev(n: ast.AST):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            l, r = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(r) > 1000:
                raise SkillError("exponent too large")
            return _BIN[type(n.op)](l, r)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _UN:
            return _UN[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Name) and n.id in _CONSTS:
            return _CONSTS[n.id]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise SkillError(f"unsupported expression element: {ast.dump(n)[:60]}")

    try:
        return ev(ast.parse(expr.replace("^", "**"), mode="eval"))
    except SkillError:
        raise
    except (SyntaxError, ZeroDivisionError, ValueError, OverflowError, TypeError) as e:
        raise SkillError(f"cannot evaluate: {e}") from e


class Calculator(Skill):
    name = "calculator"
    triggers = r"\d\s*(%|percent)|\d\s*[-+*/x×÷^]\s*\d|\bsquare root\b"
    keywords = "math maths calculate compute power squared percent times plus minus divided multiply sum total how much"
    description = "Evaluate a math expression exactly, e.g. '17.5% of 240' as '0.175*240', or 'sqrt(2)*pi'. Use instead of mental math."
    parameters = {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}

    def run(self, expression: str) -> str:
        v = safe_eval(expression)
        if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
            v = int(v)
        return f"{expression} = {v}"
