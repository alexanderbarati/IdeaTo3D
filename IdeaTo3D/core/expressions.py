"""A tiny, safe evaluator for Fusion-style expressions.

Fusion evaluates the real expressions itself. This evaluator exists so the
plan can be validated and checked for printability *before* anything is built
(and in unit tests, outside Fusion). It supports numbers with units
(mm, cm, m, in, deg, rad), parameter names, + - * / ^ ( ) and a few math
functions. Lengths are returned in millimetres, angles in degrees.
"""

import ast
import math
import re

LENGTH_UNITS = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "inch": 25.4, "ft": 304.8}
ANGLE_UNITS = {"deg": 1.0, "rad": 180.0 / math.pi}

_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "min": min,
    "max": max,
    "floor": math.floor,
    "ceil": math.ceil,
    "round": round,
    "sin": lambda d: math.sin(math.radians(d)),
    "cos": lambda d: math.cos(math.radians(d)),
    "tan": lambda d: math.tan(math.radians(d)),
}
_CONSTS = {"PI": math.pi, "pi": math.pi}

_UNIT_RE = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?\s*(mm|cm|m|inch|in|ft|deg|rad)\b")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RESERVED = set(_FUNCS) | set(_CONSTS) | set(LENGTH_UNITS) | set(ANGLE_UNITS)


class ExpressionError(ValueError):
    pass


def referenced_names(expr):
    """Parameter names used by an expression (units and functions excluded)."""
    stripped = _UNIT_RE.sub("0", str(expr))
    return {n for n in _IDENT_RE.findall(stripped) if n not in _RESERVED}


def _prepare(expr):
    text = str(expr).strip()
    if not text:
        raise ExpressionError("empty expression")

    def repl(m):
        num, unit = m.group(1), m.group(2)
        factor = LENGTH_UNITS.get(unit) or ANGLE_UNITS.get(unit)
        return "({}*{})".format(num, repr(factor))

    text = _UNIT_RE.sub(repl, text)
    return text.replace("^", "**")


def evaluate(expr, params=None):
    """Evaluate ``expr`` with ``params`` (name -> float, already in mm/deg)."""
    params = params or {}
    try:
        tree = ast.parse(_prepare(expr), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError("cannot parse '{}': {}".format(expr, exc.msg))

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div):
                if b == 0:
                    raise ExpressionError("division by zero in '{}'".format(expr))
                return a / b
            if isinstance(node.op, ast.Pow):
                return a ** b
            if isinstance(node.op, ast.Mod):
                return a % b
        if isinstance(node, ast.UnaryOp):
            v = ev(node.operand)
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.UAdd):
                return v
        if isinstance(node, ast.Name):
            if node.id in params:
                return float(params[node.id])
            if node.id in _CONSTS:
                return _CONSTS[node.id]
            raise ExpressionError("unknown parameter '{}' in '{}'".format(node.id, expr))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
            return float(_FUNCS[node.func.id](*[ev(a) for a in node.args]))
        raise ExpressionError("unsupported syntax in '{}'".format(expr))

    return ev(tree)


def evaluate_parameters(parameters):
    """Evaluate a plan's parameter list in order. Returns (values, errors)."""
    values, errors = {}, []
    pending = list(parameters)
    # Parameters may reference each other in any order; iterate until stable.
    for _ in range(len(pending) + 1):
        still = []
        for p in pending:
            try:
                values[p["name"]] = evaluate(p["expression"], values)
            except ExpressionError:
                still.append(p)
        if len(still) == len(pending):
            break
        pending = still
    for p in pending:
        try:
            evaluate(p["expression"], values)
        except ExpressionError as exc:
            errors.append("Parameter '{}': {}".format(p["name"], exc))
    return values, errors
