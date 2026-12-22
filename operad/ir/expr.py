"""Declarative wiring/control AST: references, field maps, constants, predicates (all JSON)."""

from __future__ import annotations

import operator
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from operad.utils.errors import BuildError

Source = Literal["input", "step", "item", "state"]
PredOp = Literal["eq", "ne", "lt", "le", "gt", "ge", "and", "or", "not", "truthy"]
_CMP = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge}


class RefExpr(BaseModel):
    """`source` value (or the output of `step`) projected along `path`."""

    model_config = ConfigDict(frozen=True)
    source: Source
    step: str | None = None
    path: tuple[str | int, ...] = ()


class Const(BaseModel):
    model_config = ConfigDict(frozen=True)
    value: Any


class FieldMap(BaseModel):
    """Construct a port model field-by-field from several upstream refs and constants."""

    fields: dict[str, RefExpr | Const]


class PredicateExpr(BaseModel):
    op: PredOp
    args: list[RefExpr | Const | PredicateExpr]

    def __and__(self, other: Any) -> PredicateExpr:
        return PredicateExpr(op="and", args=[self, as_predicate(other)])

    def __or__(self, other: Any) -> PredicateExpr:
        return PredicateExpr(op="or", args=[self, as_predicate(other)])

    def __invert__(self) -> PredicateExpr:
        return PredicateExpr(op="not", args=[self])

    def __bool__(self) -> bool:
        raise BuildError("payload_branch", "predicates are symbolic; combine with & | ~, not and/or/not/if")


Expr = RefExpr | Const | FieldMap | PredicateExpr


def as_predicate(x: Any) -> PredicateExpr:
    """Coerce a predicate, a symbolic port (truthiness), or anything exposing `_ref`."""
    if isinstance(x, PredicateExpr):
        return x
    ref = getattr(x, "_ref", None)
    if isinstance(ref, RefExpr):
        return PredicateExpr(op="truthy", args=[ref])
    raise BuildError("trace_failed", f"expected a symbolic predicate, got {type(x).__name__}")


def _key(ref: RefExpr) -> str:
    return ref.step if ref.source == "step" else ref.source  # type: ignore[return-value]


def resolve(ref: RefExpr, env: dict[str, Any]) -> Any:
    v = env[_key(ref)]
    for p in ref.path:
        v = v[p] if isinstance(p, int) or isinstance(v, dict) else getattr(v, p)
    return v


def evaluate(e: Expr, env: dict[str, Any]) -> Any:
    """Value of any expression: refs resolve, field maps -> dict, predicates -> bool."""
    if isinstance(e, RefExpr):
        return resolve(e, env)
    if isinstance(e, Const):
        return e.value
    if isinstance(e, FieldMap):
        return {k: evaluate(v, env) for k, v in e.fields.items()}
    if e.op == "and":
        return all(evaluate(a, env) for a in e.args)
    if e.op == "or":
        return any(evaluate(a, env) for a in e.args)
    if e.op == "not":
        return not evaluate(e.args[0], env)
    if e.op == "truthy":
        return bool(evaluate(e.args[0], env))
    return bool(_CMP[e.op](evaluate(e.args[0], env), evaluate(e.args[1], env)))


def refs(e: Expr) -> Iterator[RefExpr]:
    if isinstance(e, RefExpr):
        yield e
    elif isinstance(e, FieldMap):
        for v in e.fields.values():
            yield from refs(v)
    elif isinstance(e, PredicateExpr):
        for a in e.args:
            yield from refs(a)


def step_deps(e: Expr) -> list[str]:
    """Upstream step ids an expression reads, in first-use order."""
    return list(dict.fromkeys(r.step for r in refs(e) if r.source == "step"))  # type: ignore[misc]
