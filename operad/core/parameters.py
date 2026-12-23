"""Persistent trainable parameters, their constraints, and class-level `ParamField` declarations."""

from __future__ import annotations

import copy
from typing import Any, ClassVar, Generic, Literal, TypeVar

from pydantic import BaseModel

from operad.core.config import Configuration

ParamKind = Literal["text", "rules", "examples", "config", "float", "hyper", "criteria"]
In = TypeVar("In")
Out = TypeVar("Out")
T = TypeVar("T")

class Example(BaseModel, Generic[In, Out]):
    input: In
    output: Out
    sample_id: str | None = None
    tags: tuple[str, ...] = ()


class TextConstraint(BaseModel):
    max_length: int | None = None

    def check(self, v: str) -> None:
        if self.max_length is not None and len(v) > self.max_length:
            raise ValueError(f"text longer than {self.max_length}")


class ListConstraint(BaseModel):
    max_count: int | None = None
    item: TextConstraint | None = None

    def check(self, v: tuple[Any, ...]) -> None:
        if self.max_count is not None and len(v) > self.max_count:
            raise ValueError(f"more than {self.max_count} items")
        if self.item is not None:
            for x in v:
                self.item.check(x)


class NumericConstraint(BaseModel):
    min: float | None = None
    max: float | None = None

    def check(self, v: float) -> None:
        if (self.min is not None and v < self.min) or (self.max is not None and v > self.max):
            raise ValueError(f"{v} outside [{self.min}, {self.max}]")


class ChoiceConstraint(BaseModel):
    choices: tuple[Any, ...]

    def check(self, v: Any) -> None:
        if v not in self.choices:
            raise ValueError(f"{v!r} not in {self.choices}")


ParameterConstraint = TextConstraint | ListConstraint | NumericConstraint | ChoiceConstraint


class Parameter(Generic[T]):
    """One trainable value with persistent identity (`.grad` / `.momentum_state` survive writes).

    Writes (`set` / `requires_grad`) bump the owning module's cache version (`Module._touch`).
    """

    kind: ClassVar[ParamKind]
    __slots__ = ("name", "value", "_requires_grad", "grad", "momentum_state", "constraint", "_owner")

    def __init__(self, name: str, value: T, *, constraint: ParameterConstraint | None = None, owner: Any = None) -> None:
        self.name, self.constraint, self._owner = name, constraint, owner
        self._requires_grad = False
        self.grad: Any = None
        self.momentum_state: dict[str, Any] = {}
        self.value = self._checked(value)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name}={self.value!r}, requires_grad={self._requires_grad})"

    @property
    def requires_grad(self) -> bool:
        return self._requires_grad

    @requires_grad.setter
    def requires_grad(self, v: bool) -> None:
        if v != self._requires_grad:
            self._requires_grad = v
            if self._owner is not None:
                self._owner._touch()

    def coerce(self, v: Any) -> T:
        return v

    def _checked(self, v: Any) -> T:
        v = self.coerce(v)
        if self.constraint is not None:
            self.constraint.check(v)
        return v

    def read(self) -> T:
        return self.value

    def write(self, value: T) -> None:
        self.set(value)

    def set(self, value: T) -> None:
        self.value = self._checked(value)
        if self._owner is not None:
            self._owner._touch()
            self._owner._on_param_write(self.name)

    def to_json(self) -> Any:
        return self.value

    def spec(self) -> dict[str, Any]:
        c = self.constraint
        return {
            "kind": self.kind,
            "value": self.to_json(),
            "requires_grad": self._requires_grad,
            "constraint": None if c is None else {"type": type(c).__name__, **c.model_dump(mode="json")},
        }


class TextParameter(Parameter[str]):
    kind = "text"

    def coerce(self, v: Any) -> str:
        return str(v)


class RuleListParameter(Parameter[tuple[str, ...]]):
    """Stored as a tuple: in-place edits fail loudly instead of bypassing `set` (cache versions, owner)."""

    kind = "rules"

    def coerce(self, v: Any) -> tuple[str, ...]:
        return tuple(str(r) for r in v)

    def to_json(self) -> Any:
        return list(self.value)


class ExampleListParameter(Parameter[tuple[Example, ...]]):
    kind = "examples"

    def coerce(self, v: Any) -> tuple[Example, ...]:
        if not v:  # no `Example[In, Out]`: pydantic caches parametrizations weakly, re-creating one costs ~1 ms
            return ()
        o = self._owner
        model = Example[o.input, o.output] if o is not None and hasattr(o, "input") else Example
        return tuple(
            e if isinstance(e, Example) else model.model_validate(e.model_dump() if isinstance(e, BaseModel) else e)
            for e in v
        )

    def to_json(self) -> Any:
        return [e.model_dump(mode="json") for e in self.value]


class ConfigurationParameter(Parameter[Configuration]):
    kind = "config"

    def coerce(self, v: Any) -> Configuration:
        return v if isinstance(v, Configuration) else Configuration.model_validate(v or {})

    def to_json(self) -> Any:
        return self.value.model_dump(mode="json")


class FloatParameter(Parameter[float]):
    kind = "float"

    def coerce(self, v: Any) -> float:
        return float(v)


class HyperParameter(Parameter[Any]):
    kind = "hyper"


class CriteriaParameter(Parameter[dict[str, str]]):
    kind = "criteria"

    def coerce(self, v: Any) -> dict[str, str]:
        return dict(v or {})


_MISSING: Any = object()


class ParamField:
    """Class-level declaration of a trainable field; instances read/write `obj._params[name]`."""

    def __init__(self, cls: type[Parameter], default: Any, constraint: ParameterConstraint | None = None) -> None:
        self.cls, self.default, self.constraint = cls, default, constraint
        self.name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name

    def __get__(self, obj: Any, objtype: type | None = None) -> Any:
        return self.default if obj is None else obj._params[self.name].value

    def __set__(self, obj: Any, value: Any) -> None:
        obj._params[self.name].set(value)

    def with_default(self, default: Any) -> ParamField:
        return ParamField(self.cls, default, self.constraint)

    def make(self, owner: Any, value: Any = _MISSING) -> Parameter:
        v = copy.deepcopy(self.default) if value is _MISSING else value
        return self.cls(self.name, v, constraint=self.constraint, owner=owner)


def text(default: str = "", **c: Any) -> Any:
    return ParamField(TextParameter, default, TextConstraint(**c) if c else None)


def rules(default: Any = (), **c: Any) -> Any:
    return ParamField(RuleListParameter, default, ListConstraint(**c) if c else None)


def examples(default: Any = ()) -> Any:
    return ParamField(ExampleListParameter, default)


def config(default: Configuration | None = None) -> Any:
    return ParamField(ConfigurationParameter, default)


def floating(default: float, **c: Any) -> Any:
    return ParamField(FloatParameter, default, NumericConstraint(**c) if c else None)


def hyper(default: Any, choices: Any = None) -> Any:
    return ParamField(HyperParameter, default, ChoiceConstraint(choices=tuple(choices)) if choices is not None else None)


def criteria(default: dict[str, str] | None = None) -> Any:
    return ParamField(CriteriaParameter, default)
