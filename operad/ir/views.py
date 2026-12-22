"""Lean projections of a `WorkflowSpec`: Mermaid flowchart and a JSON node/edge graph."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from operad.ir.expr import refs
from operad.ir.spec import OUTPUT_STEP, WorkflowSpec, join


def _edges(spec: WorkflowSpec) -> Iterator[tuple[str, str, str]]:
    """(source path, target path, kind) with kind in contains | back | data."""
    graphs = {e.parent for e in spec.edges}
    for n in spec.nodes:
        if n.parent is not None and n.parent not in graphs:
            yield n.parent, n.path, "back" if n.is_back_edge else "contains"
    for e in spec.edges:
        dst = e.parent if e.step == OUTPUT_STEP else join(e.parent, e.step.split("#")[0])
        srcs = [join(e.parent, d.split("#")[0]) for d in e.depends_on]
        if any(r.source == "input" for r in refs(e.binding)):
            srcs.insert(0, e.parent)
        for s in dict.fromkeys(srcs):
            if s != dst:
                yield s, dst, "data"


def _id(path: str) -> str:
    return "root" if not path else "n_" + re.sub(r"\W", "_", path)


def _label(spec: WorkflowSpec, name: str) -> str:
    return name or spec.root.rpartition(":")[2]


def to_mermaid(spec: WorkflowSpec) -> str:
    lines = ["flowchart TD"]
    for n in spec.nodes:
        lines.append(f'  {_id(n.path)}["{_label(spec, n.name)} · {n.composite_kind or n.node_kind}"]')
    arrows = {"contains": "-->", "data": "==>", "back": "-.->|loop|"}
    for s, d, kind in _edges(spec):
        lines.append(f"  {_id(s)} {arrows[kind]} {_id(d)}")
    return "\n".join(lines)


def to_io_graph(spec: WorkflowSpec) -> dict[str, Any]:
    nodes = [
        {
            "id": n.path,
            "name": _label(spec, n.name),
            "class": n.class_path,
            "kind": n.node_kind,
            "composite_kind": n.composite_kind,
            "input": spec.types[n.input_type].name,
            "output": spec.types[n.output_type].name,
        }
        for n in spec.nodes
    ]
    edges = [{"source": s, "target": d, "kind": k} for s, d, k in _edges(spec)]
    return {"spec_digest": spec.spec_digest, "nodes": nodes, "edges": edges}
