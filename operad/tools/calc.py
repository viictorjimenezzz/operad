"""`$0` arithmetic tool: an `ast`-whitelisted, Decimal (34 digits) evaluator (never `eval`/`exec`)."""

from __future__ import annotations

import ast
import decimal
from collections.abc import Callable
from decimal import Decimal

from operad.tools import tool

__all__ = ["NumericCalcTool", "calculate", "evaluate"]

MAX_CHARS, MAX_DEPTH, MAX_EXPONENT = 500, 32, 1000
_CTX = decimal.Context(prec=34, Emax=1000, Emin=-1000, rounding=decimal.ROUND_HALF_EVEN,
                       traps=[decimal.Overflow, decimal.Underflow, decimal.DivisionByZero, decimal.InvalidOperation])  # fmt: skip
_BIN: dict[type, Callable[[Decimal, Decimal], Decimal]] = {
    ast.Add: Decimal.__add__, ast.Sub: Decimal.__sub__, ast.Mult: Decimal.__mul__, ast.Div: Decimal.__truediv__,
}  # fmt: skip


def _round(x: Decimal, digits: Decimal = Decimal(0)) -> Decimal:
    """Half-up (financial) rounding to `digits` decimals."""
    if digits != digits.to_integral_value() or not -20 <= digits <= 20:
        raise ValueError("round() digits must be an integer in [-20, 20]")
    return x.quantize(Decimal(1).scaleb(-int(digits)), rounding=decimal.ROUND_HALF_UP)


def _pow(a: Decimal, b: Decimal) -> Decimal:
    if abs(b) > MAX_EXPONENT:
        raise ValueError(f"exponent {b} exceeds +/-{MAX_EXPONENT}")
    return a**b


def _cagr(begin: Decimal, end: Decimal, years: Decimal) -> Decimal:
    return (_pow(end / begin, 1 / years) - 1) * 100


_FUNCS: dict[str, Callable[..., Decimal]] = {
    "abs": abs, "round": _round, "min": min, "max": max, "sum": lambda *xs: sum(xs, Decimal(0)),
    "pct_change": lambda a, b: (b - a) / abs(a) * 100,  # percent change from a to b (sign follows the move)
    "cagr": _cagr,  # compound annual growth rate, percent
    "ratio": lambda a, b: a / b,
}  # fmt: skip


def _eval(node: ast.AST, depth: int) -> Decimal | list[Decimal]:
    if depth > MAX_DEPTH:
        raise ValueError(f"expression nests deeper than {MAX_DEPTH}")
    match node:
        case ast.Constant(value=bool()):
            raise ValueError("booleans are not numbers")
        case ast.Constant(value=int() | Decimal() as v):
            d = Decimal(v)
            if abs(d.adjusted()) > _CTX.Emax:
                raise ValueError(f"number out of range: {d:.3E}")
            return d
        case ast.UnaryOp(op=ast.USub() | ast.UAdd() as op, operand=x):
            v = _num(x, depth)
            return -v if isinstance(op, ast.USub) else +v
        case ast.BinOp(left=a, op=op, right=b) if type(op) in _BIN or isinstance(op, ast.Pow):
            f = _pow if isinstance(op, ast.Pow) else _BIN[type(op)]
            return f(_num(a, depth), _num(b, depth))
        case ast.List(elts=xs) | ast.Tuple(elts=xs):
            return [_num(x, depth) for x in xs]
        case ast.Call(func=ast.Name(id=name), args=args, keywords=[]) if name in _FUNCS:
            vals = [_eval(a, depth + 1) for a in args]
            if len(vals) == 1 and isinstance(vals[0], list) and name in ("min", "max", "sum"):
                vals = vals[0]
            if any(isinstance(v, list) for v in vals):
                raise ValueError(f"{name}() takes numbers (min/max/sum also take one literal list)")
            try:
                return _FUNCS[name](*vals)
            except TypeError as exc:
                raise ValueError(f"{name}(): {exc}") from None
    raise ValueError(f"unsupported syntax: {ast.unparse(node)[:60]!r} (numbers, + - * / **, ( ), {', '.join(_FUNCS)})")


def _num(node: ast.AST, depth: int) -> Decimal:
    v = _eval(node, depth + 1)
    if isinstance(v, list):
        raise ValueError("a list is only allowed as the single argument of min/max/sum")
    return v


def evaluate(expression: str) -> Decimal:
    """Decimal (34 digits) value of an arithmetic expression; `ValueError` outside the whitelist or when non-finite."""
    if len(expression) > MAX_CHARS:
        raise ValueError(f"expression longer than {MAX_CHARS} chars: split it into steps")
    source = expression.strip()
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"invalid expression: {exc.msg}") from None
    for n in ast.walk(tree):  # float literals -> exact Decimals of their source text (never binary-rounded)
        if isinstance(n, ast.Constant) and isinstance(n.value, float):
            n.value = Decimal(ast.get_source_segment(source, n).replace("_", ""))  # type: ignore[union-attr]
    with decimal.localcontext(_CTX):
        try:
            v = _num(tree.body, 0)
        except decimal.DivisionByZero:
            raise ValueError("division by zero") from None
        except (decimal.Overflow, decimal.Underflow, decimal.InvalidOperation) as exc:
            raise ValueError(f"undefined or out-of-range result ({type(exc).__name__})") from None
    if not v.is_finite():  # e.g. 0 ** -1 = Infinity (Decimal does not signal it)
        raise ValueError("undefined or out-of-range result (non-finite)")
    return v


@tool
def calculate(expression: str) -> str:
    """Decimal arithmetic (34 significant digits): returns the value of one expression as a decimal string.

    Args:
        expression: Numbers, + - * / ** ( ); abs, round(x, digits), min, max, sum (numbers or one [list]), pct_change(old, new) and cagr(begin, end, years) in percent, ratio(a, b).
    """
    with decimal.localcontext(_CTX):  # a private copy: no shared/global context flags are touched
        v = evaluate(expression).normalize()
    return format(v, "f") if -30 < v.adjusted() < 40 else str(v)  # plain digits unless astronomically large/small


NumericCalcTool = calculate  # the spec-serializable Tool (import path `operad.tools.calc:calculate`)
