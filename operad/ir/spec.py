"""Zero-pickle JSON IR: `WorkflowSpec` <-> `Module` trees, addressed by SHA-256 `spec_digest`.
Specs are code references: `from_spec` imports (executes) every `class_path`, so `load` imports only trusted prefixes
(`operad.`, `allow_imports`, `OPERAD_TRUSTED_IMPORTS`). `spec_digest` is an integrity check, not authentication."""

from __future__ import annotations

import functools
import importlib
import inspect
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from operad.ir.expr import FieldMap, PredicateExpr, RefExpr
from operad.runtime.trace import CompositeKind, NodeKind
from operad.utils.errors import BuildError, error_text
from operad.utils.files import atomic_write
from operad.utils.hashing import sha256_hex

if TYPE_CHECKING:
    from operad.core.module import Module

VERSION = "operad.workflow.v1"
OUTPUT_STEP = "__output__"
TRUSTED_IMPORTS_ENV = "OPERAD_TRUSTED_IMPORTS"
_TRUSTED = {"operad"}


class TypeSpec(BaseModel):
    name: str
    import_path: str | None
    json_schema: dict[str, Any]


class NodeSpec(BaseModel):
    path: str
    parent: str | None
    name: str
    class_path: str
    node_kind: NodeKind
    composite_kind: CompositeKind | None = None
    input_type: str
    output_type: str
    attrs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, dict[str, Any]] = Field(default_factory=dict)
    pinned_rules: list[str] = Field(default_factory=list)
    predicate: PredicateExpr | None = None
    is_back_edge: bool = False


class EdgeSpec(BaseModel):
    parent: str
    step: str
    binding: RefExpr | FieldMap
    depends_on: list[str] = Field(default_factory=list)


class WorkflowSpec(BaseModel):
    version: Literal["operad.workflow.v1"] = VERSION
    root: str
    types: dict[str, TypeSpec]
    nodes: list[NodeSpec]
    edges: list[EdgeSpec] = Field(default_factory=list)
    spec_digest: str = ""

    def compute_digest(self) -> str:
        """Workflow identity: excludes training-only state (`requires_grad`), so marking trainable keeps it."""
        data = self.model_dump(mode="json", exclude={"spec_digest"})
        for node in data["nodes"]:
            for p in node["params"].values():
                p.pop("requires_grad", None)
        return sha256_hex(data)


class WorkflowBundle(BaseModel):
    spec: WorkflowSpec
    metadata: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def stamped(cls, spec: WorkflowSpec, **metadata: Any) -> WorkflowBundle:
        """A bundle whose `metadata` extends (never overrides) operad_version/created_at."""
        from datetime import UTC, datetime
        from importlib.metadata import PackageNotFoundError, version

        try:
            operad_version = version("operad")
        except PackageNotFoundError:  # a source tree without installed metadata
            operad_version = "unknown"
        return cls(spec=spec, metadata={**metadata, "operad_version": operad_version, "created_at": datetime.now(UTC).isoformat()})

    def save(self, path: str | Path) -> Path:
        """Atomic: readers never see a partial bundle."""
        return atomic_write(path, self.model_dump_json(indent=2))

    @classmethod
    def load(cls, path: str | Path) -> WorkflowBundle:
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))


def import_path(obj: Any) -> str:
    """`module:Qualname` (generics: `pkg:MapIn[pkg:Q]`) of an importable object, else BuildError("not_serializable")."""
    meta = getattr(obj, "__pydantic_generic_metadata__", None)
    if meta and meta["origin"] is not None and all(isinstance(a, type) for a in meta["args"]):
        return f"{import_path(meta['origin'])}[{','.join(import_path(a) for a in meta['args'])}]"
    path = f"{obj.__module__}:{obj.__qualname__}"
    try:
        found = load(path, check=False)  # the object is already imported: nothing new executes
    except BuildError:
        found = None
    if found is not obj:
        raise BuildError("not_serializable", f"{path} is not importable (lambda, local, or dynamic object)")
    return path


def allow_imports(*prefixes: str) -> None:
    """Trust `load`/`from_spec` imports of these packages (e.g. "myproject") for this process."""
    _TRUSTED.update(p.rstrip(".") for p in prefixes)


def load(path: str, *, check: bool = True) -> Any:
    """`module:Qualname` (or generic `origin[arg,...]`) -> object; BuildError("invalid_spec") before importing
    or resolving anything outside the trusted prefixes (`allow_imports` / OPERAD_TRUSTED_IMPORTS), or when the
    module/name does not resolve. Checked paths never reach past the trusted code: no `__`-prefixed (dunder) qualname
    segment, no segment that is a module, and every class / function on the way defined under a trusted prefix."""
    head, generic, args = path.partition("[")
    if generic:
        parts, depth, start = [], 0, 0
        for i, ch in enumerate(args[:-1]):  # split on top-level commas only
            depth += (ch == "[") - (ch == "]")
            if ch == "," and not depth:
                parts.append(args[start:i])
                start = i + 1
        try:
            return load(head, check=check)[tuple(load(a, check=check) for a in [*parts, args[start:-1]])]
        except TypeError as e:  # not a generic, or the wrong arity
            raise BuildError("invalid_spec", f"cannot load {path!r}: {error_text(e)}") from e
    mod, _, qual = path.partition(":")
    trusted = (*_TRUSTED, *(e.strip().rstrip(".") for e in os.environ.get(TRUSTED_IMPORTS_ENV, "").split(",")))
    untrusted = lambda m: not any(f"{m}.".startswith(f"{p}.") for p in trusted if p)  # noqa: E731
    if check and (untrusted(mod) or any(s.startswith("__") for s in qual.split("."))):
        raise BuildError(
            "invalid_spec", f"untrusted import path {path!r}: register its package with allow_imports() or {TRUSTED_IMPORTS_ENV}"
        )
    try:
        obj: Any = importlib.import_module(mod)
        for part in qual.split("."):
            obj = getattr(obj, part)
            if check and (inspect.ismodule(obj) or (isinstance(obj, type) or inspect.isroutine(obj)) and untrusted(obj.__module__)):
                raise BuildError("invalid_spec", f"untrusted import path {path!r}: {part!r} is a module or untrusted code")
    except (ImportError, AttributeError) as e:  # a moved/removed name: an invalid spec (Studio 422), never a 500
        raise BuildError("invalid_spec", f"cannot load {path!r}: {error_text(e)}") from e
    return obj


@functools.cache
def type_spec(cls: type[BaseModel]) -> TypeSpec:
    """Cached per class: JSON schema (draft 2020-12) is generated once per type per process."""
    try:
        path: str | None = import_path(cls)
    except BuildError:
        path = None
    return TypeSpec(name=cls.__name__, import_path=path, json_schema=cls.model_json_schema())


@functools.cache
def type_key(cls: type[BaseModel]) -> str:
    """Import path, or `Name@<schema hash>` for dynamic/generic models (unique per schema)."""
    ts = type_spec(cls)
    return ts.import_path or f"{cls.__qualname__}@{sha256_hex(ts.json_schema)[:12]}"


def join(path: str, name: str) -> str:
    return f"{path}.{name}" if path else name


def to_spec(module: Module) -> WorkflowSpec:
    from operad.core.module import Module

    module.build()
    types: dict[str, TypeSpec] = {}
    nodes: list[NodeSpec] = []
    edges: list[EdgeSpec] = []

    def tkey(cls: type[BaseModel]) -> str:
        key = type_key(cls)
        if key not in types:
            types[key] = type_spec(cls).model_copy(deep=True)  # never share the process-wide cached object
        return key

    def visit(m: Module, path: str, parent: str | None, name: str, back: bool) -> None:
        attrs = m._spec_attrs()
        if type(m)._from_spec.__func__ is Module._from_spec.__func__:  # the default constructor call must work
            kw = type(m)._spec_kwargs(attrs, m._children, m._predicate)
            try:
                inspect.signature(type(m)).bind(**kw)
            except TypeError:
                msg = f"{type(m).__qualname__} needs _spec_fields/_from_spec (its __init__ cannot take {sorted(kw)})"
                raise BuildError("not_serializable", msg, path=path) from None
        nodes.append(
            NodeSpec(
                path=path,
                parent=parent,
                name=name,
                class_path=import_path(type(m)),
                node_kind=m.node_kind,
                composite_kind=m.composite_kind,
                input_type=tkey(m.input),
                output_type=tkey(m.output),
                attrs=attrs,
                params={n: p.spec() for n, p in m._params.items()},
                pinned_rules=list(getattr(m, "pinned_rules", ())),
                predicate=m._predicate,
                is_back_edge=back,
            )
        )
        edges.extend(m._spec_edges(path))
        for n, c in m._children.items():
            visit(c, join(path, n), path, n, n in m._back_edges)

    visit(module, "", None, "", False)
    spec = WorkflowSpec(root=nodes[0].class_path, types=types, nodes=nodes, edges=edges)
    spec.spec_digest = spec.compute_digest()
    return spec


def from_spec(spec: WorkflowSpec | dict[str, Any] | str) -> Module:
    """Rebuild a module tree from JSON; graphs come from `edges` (forward is not re-run)."""
    spec = WorkflowSpec.model_validate_json(spec) if isinstance(spec, str) else WorkflowSpec.model_validate(spec)  # an instance as is
    if spec.spec_digest and spec.spec_digest != spec.compute_digest():
        raise BuildError("schema_drift", "spec_digest does not match content")
    kids: dict[str | None, list[NodeSpec]] = {}
    for n in spec.nodes:
        kids.setdefault(n.parent, []).append(n)
    graph: dict[str, list[EdgeSpec]] = {}
    for e in spec.edges:
        graph.setdefault(e.parent, []).append(e)
    if stray := graph.keys() - (by_path := {n.path: n for n in spec.nodes}).keys():
        raise BuildError("invalid_spec", f"edges of an unknown node {min(stray)!r}")

    from operad.core.module import Module

    def make(node: NodeSpec) -> Module:
        cls = load(node.class_path)
        if not (isinstance(cls, type) and issubclass(cls, Module)):
            raise BuildError("invalid_spec", f"{node.class_path} is not a Module subclass", path=node.path)
        m = cls._from_spec(node, {c.name: make(c) for c in kids.get(node.path, ())})
        for name, ps in node.params.items():
            if (p := m._params.get(name)) is None:
                raise BuildError("schema_drift", f"unknown parameter {name!r}", path=node.path)
            p.set(ps["value"])
            p.requires_grad = ps["requires_grad"]
        if node.path in graph:
            m._load_edges(graph[node.path])
        return m

    (root_node,) = kids[None]
    root = make(root_node).build()
    for path, m in root.named_modules():
        node = by_path[path]
        for cls, key in ((m.input, node.input_type), (m.output, node.output_type)):
            if type_spec(cls).json_schema != spec.types[key].json_schema:
                raise BuildError("schema_drift", f"{key} schema differs from the spec", path=path)
    return root
