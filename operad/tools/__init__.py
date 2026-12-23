"""Typed tools: `@tool` functions with inferred arg/result models, run through the `tool` effect."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from typing import Any, Generic, Self, TypeVar, get_type_hints

from pydantic import BaseModel, Field, ValidationError, create_model

from operad.core.build import coerce
from operad.core.module import Module
from operad.ir.spec import NodeSpec, import_path, load
from operad.runtime.effects import effect
from operad.utils.errors import BudgetExceeded, CassetteMiss
from operad.utils.hashing import sha256_hex

__all__ = ["Tool", "ToolNode", "tool"]

Args = TypeVar("Args", bound=BaseModel)
Out = TypeVar("Out", bound=BaseModel)


def _parse_doc(doc: str) -> tuple[str, dict[str, str]]:
    """Google-style docstring -> (description, {arg: description})."""
    head, _, rest = doc.partition("\nArgs:\n")
    section = re.split(r"\n(?=\S)", rest)[0]
    return head.strip(), dict(re.findall(r"^\s+(\w+)[^:\n]*:\s*(.+)$", section, re.M))


class Tool(Generic[Args, Out]):
    """A sync/async callable with a pydantic `args` model and `output` model (non-models wrap as `result`)."""

    def __init__(self, fn: Callable[..., Any], *, name: str | None = None, description: str | None = None) -> None:
        self.fn, self.name = fn, name or fn.__name__
        summary, arg_docs = _parse_doc(inspect.getdoc(fn) or "")
        self.description = description or summary
        hints = get_type_hints(fn)
        stem = "".join(w.capitalize() for w in self.name.split("_"))
        self.args: type[BaseModel] = create_model(
            f"{stem}Args",
            **{
                p.name: (hints.get(p.name, Any), Field(... if p.default is p.empty else p.default, description=arg_docs.get(p.name)))
                for p in inspect.signature(fn).parameters.values()
            },
        )  # fmt: skip
        ret = hints.get("return", Any)
        self._wrap = not (isinstance(ret, type) and issubclass(ret, BaseModel))
        self.output: type[BaseModel] = create_model(f"{stem}Result", result=(ret, ...)) if self._wrap else ret
        self.schema = {"name": self.name, "description": self.description, "parameters": self.args.model_json_schema()}
        # Cassette identity: name + description + qualname + arg/output schemas, never the module path (`__main__` under
        # `python script.py`). Editing the docstring (the description, arg docs) therefore changes the keys: re-record.
        self._schema_hash = sha256_hex({"args": self.schema["parameters"], "output": self.output.model_json_schema(),
                                        "description": self.description, "qualname": fn.__qualname__})  # fmt: skip
        self.__module__, self.__qualname__ = fn.__module__, fn.__qualname__  # import path of the decorated name

    def __repr__(self) -> str:
        return f"Tool({self.name!r})"

    async def run(self, args: Args | dict[str, Any]) -> Out:
        """Graph-node call: a failing body raises (`RuntimeError`, also on replay of a recorded failure)."""
        response = await self._call(coerce(self.args, args))
        if _ERROR in response:
            raise RuntimeError(f"tool {self.name!r} failed: {response[_ERROR]}")
        return self.output.model_validate(response)  # type: ignore[return-value]

    async def respond(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Model-facing call: invalid arguments or a failing body come back as `{"error": "<Type>: <msg>"}`."""
        try:
            a = coerce(self.args, arguments)
        except ValidationError as exc:
            return {"error": _describe(exc)}
        response = await self._call(a)
        return {"error": response[_ERROR]} if _ERROR in response else response

    async def _call(self, a: BaseModel) -> dict[str, Any]:
        """One `tool` effect; body failures are recorded (as `{_ERROR: msg}`) so replays reproduce them."""
        payload = a.model_dump(mode="json")

        async def call() -> dict[str, Any]:
            try:
                y = self.fn(**{k: getattr(a, k) for k in self.args.model_fields})
                if inspect.isawaitable(y):
                    y = await y
                return (self.output(result=y) if self._wrap else coerce(self.output, y)).model_dump(mode="json")
            except (BudgetExceeded, CassetteMiss):
                raise
            except Exception as exc:
                return {_ERROR: _describe(exc)}

        key = {"tool": self.name, "schema_hash": self._schema_hash, "input_hash": sha256_hex(payload)}
        return await effect("tool", {"name": self.name, "arguments": payload}, call, key=key)


_ERROR = "__tool_error__"


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def tool(fn: Callable[..., Any] | None = None, /, *, name: str | None = None, description: str | None = None) -> Any:
    """`@tool` or `@tool(name=..., description=...)`; module-level tools are spec-serializable."""
    if fn is None:
        return lambda f: Tool(f, name=name, description=description)
    return Tool(fn, name=name, description=description)


class ToolNode(Module[Args, Out]):
    """A tool as a graph node: zero prompt parameters, serialized by the tool's import path."""

    node_kind = "platform"

    def __init__(self, tool: Tool) -> None:
        super().__init__()
        self.tool, self.input, self.output = tool, tool.args, tool.output

    async def forward(self, x: Args) -> Out:
        return await self.tool.run(x)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"tool": import_path(self.tool)}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(load(node.attrs["tool"]))
