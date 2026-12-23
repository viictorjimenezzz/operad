"""Lean projections of a `WorkflowSpec`: Mermaid flowchart, the canonical Studio node/edge graph, and the static
execution envelope."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from functools import reduce
from itertools import pairwise
from operator import or_
from typing import Any

from pydantic import BaseModel

from operad.core.config import resolve_model
from operad.ir.expr import Const, FieldMap, PredicateExpr, RefExpr, refs
from operad.ir.spec import OUTPUT_STEP, NodeSpec, WorkflowSpec, join
from operad.runtime.trace import TraceFrame, WorkflowTrace
from operad.utils.hashing import sha256_hex


def _id(path: str) -> str:
    return "root" if not path else "n_" + re.sub(r"\W", "_", path)


def _label(spec: WorkflowSpec, name: str) -> str:
    return name or spec.root.rpartition(":")[2]


def to_mermaid(spec: WorkflowSpec) -> str:
    lines = ["flowchart TD"]
    for n in spec.nodes:
        lines.append(f'  {_id(n.path)}["{_label(spec, n.name)} · {n.composite_kind or n.node_kind}"]')
    arrows = {"contains": "-->", "loop_back": "-.->|loop|"}
    for s, d, kind in dict.fromkeys((s, d, k) for s, d, k, _ in _typed_edges(spec, _kids(spec))):
        lines.append(f"  {_id(s)} {arrows.get(kind, '==>')} {_id(d)}")
    return "\n".join(lines)


_OPS = {"eq": "==", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}


def _ref(r: RefExpr) -> str:
    return ".".join(map(str, [r.step if r.source == "step" else r.source, *r.path]))


def _pretty(e: RefExpr | Const | PredicateExpr) -> str:
    """Human-readable predicate, e.g. `(state.score >= 0.8 and not state.done)`."""
    if isinstance(e, RefExpr):
        return _ref(e)
    if isinstance(e, Const):
        return repr(e.value)
    a = [_pretty(x) for x in e.args]
    if e.op in ("and", "or"):
        return "(" + f" {e.op} ".join(a) + ")"
    if e.op == "not":
        return f"not {a[0]}"
    return a[0] if e.op == "truthy" else f"{a[0]} {_OPS[e.op]} {a[1]}"


def _value(n: NodeSpec, name: str) -> Any:
    return (n.params.get(name) or {}).get("value")


def _model(n: NodeSpec) -> str | None:
    cfg = _value(n, "config") or n.attrs.get("config") or {}
    model = cfg.get("model") if isinstance(cfg, dict) else None
    return resolve_model(model) if model else None


def _calibration(outs: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean confidence / entropy / per-label probability over `DecisionOut` dumps."""
    n, labels = len(outs), dict.fromkeys(k for d in outs for k in d.get("probabilities") or {})
    return {
        "n": n,
        "escalations": sum(bool(d.get("needs_escalation")) for d in outs),
        "mean_confidence": sum(d.get("confidence") or 0.0 for d in outs) / n,
        "mean_entropy": sum(d.get("entropy") or 0.0 for d in outs) / n,
        "labels": [{"label": k, "mean_p": sum((d.get("probabilities") or {}).get(k, 0.0) for d in outs) / n} for k in labels],
    }


def _decision(mine: list[TraceFrame]) -> dict[str, Any] | None:
    """`trace_stats.decision` from `DecisionOut` or `ScoredBatchOut` (per-axis) frame dumps.

    With axes, the top-level stats are the first (relevance) axis's: labels are never pooled across axes.
    """
    outs: list[dict[str, Any]] = []
    axes: dict[str, list[dict[str, Any]]] = {}
    for f in mine:
        d = f.output_dump if isinstance(f.output_dump, dict) else {}
        if "probabilities" in d:
            outs.append(d)
        for item in d.get("items") or ():
            for axis, score in (item.get("scores") or {}).items() if isinstance(item, dict) else ():
                axes.setdefault(axis, []).append(score)
    if axes:
        stats = _calibration(next(iter(axes.values())))
        stats["axes"] = [{"axis": a, "labels": (c := _calibration(ds))["labels"], "escalations": c["escalations"]} for a, ds in axes.items()]
        return stats
    return _calibration(outs) if outs else None


def _verdicts(mine: list[TraceFrame]) -> list[dict[str, Any]] | None:
    """Per-iteration ✓/✗ of a loop-body leaf that produces a boolean `sufficient` / `ok` (e.g. a hop auditor).

    Leaves that merely pass the flag through (it is already in their input) are not verdicts.
    """
    out = []
    for f in mine:
        d = f.output_dump if isinstance(f.output_dump, dict) else {}
        seen = f.input_dump if isinstance(f.input_dump, dict) else {}
        ok = next((d[k] for k in ("sufficient", "ok") if isinstance(d.get(k), bool) and k not in seen), None)
        if ok is not None:
            notes = {k: d[k] for k in ("next_query", "missing_bridge") if isinstance(d.get(k), str) and d[k]}
            out.append({"iteration": f.iteration_or_item_index, "ok": ok, **notes})
    return out or None


def _node(spec: WorkflowSpec, n: NodeSpec, kids: dict[str, NodeSpec], ran: dict[str, list[TraceFrame]], in_body: bool) -> dict[str, Any]:
    mine = ran.get(n.path, [])
    loop = n.composite_kind == "loop"
    body = ran.get(join(n.path, "body"), []) if loop else []  # body frames carry the iteration index
    is_decision = "confidence_threshold" in n.params and bool({"criteria", "axes"} & n.params.keys())
    decision = {"confidence_threshold": _value(n, "confidence_threshold"),
                **{k: list(_value(n, k) or {}) for k in ("axes", "criteria") if k in n.params}} if is_decision else None  # fmt: skip
    stats = None
    if mine:
        stats = {
            "executions": len(mine),
            "status": "error" if any(f.status == "error" for f in mine) else "ok",
            "latency_ms": sum(f.latency_ms for f in mine),
            "cost_microusd": sum(f.cost_microusd for f in mine),
            "cached_input_tokens": sum(f.cached_input_tokens for f in mine),
            "citations_minted": sum(len(f.minted_citations) for f in mine),
            "fired_branches": list(dict.fromkeys(b for f in mine for b in f.fired_branches)),
            "decision": _decision(mine) if is_decision else None,
            # Loops: most iterations any execution ran; converged = `until` held in every execution (else max_iter hit).
            "iterations": max((f.iteration_or_item_index or 0) + 1 for f in body) if body else None,
            "converged": all(f.converged is not False for f in mine) if loop else None,
            "verdicts": _verdicts(mine) if in_body and n.node_kind != "composite" else None,
        }
    return {
        "path": n.path,
        "parent_path": n.parent,
        "name": _label(spec, n.name),
        "class": n.class_path.rpartition(":")[2],
        "node_kind": n.node_kind,
        "composite_kind": n.composite_kind,
        "input_type": spec.types[n.input_type].name,
        "output_type": spec.types[n.output_type].name,
        "model": _model(n),
        "is_decision_leaf": is_decision,
        "decision": decision,
        "pinned_rules": list(n.pinned_rules),
        "pinned_rules_sha256": sha256_hex(list(n.pinned_rules)) if n.pinned_rules else None,
        "trainable_params": [{"name": k, "kind": p.get("kind"), "requires_grad": bool(p.get("requires_grad"))} for k, p in n.params.items()],
        "loop": {"max_iter": n.attrs.get("max_iter"), "until": _pretty(n.predicate) if n.predicate is not None else None} if loop else None,
        "map": {"concurrency": n.attrs.get("concurrency")} if n.composite_kind == "map" else None,
        "router_branches": [k for k in kids if k not in ("selector", "merge")] if n.composite_kind == "router" else [],
        "trace_stats": stats,
    }


def _kids(spec: WorkflowSpec) -> dict[str, dict[str, NodeSpec]]:
    """Each node's children by name, in spec order."""
    kids: dict[str, dict[str, NodeSpec]] = {n.path: {} for n in spec.nodes}
    for n in spec.nodes:
        if n.parent is not None:
            kids[n.parent][n.name] = n
    return kids


def _typed_edges(spec: WorkflowSpec, kids: dict[str, dict[str, NodeSpec]]) -> Iterator[tuple[str, str, str, list[dict[str, str]]]]:
    """(source, target, edge_kind, field_mappings) for the structural and dataflow edges of the spec."""
    for n in spec.nodes:
        if n.parent is not None:
            yield n.parent, n.path, "contains", []
            if n.is_back_edge:
                yield n.path, n.parent, "loop_back", []
        names, at = kids[n.path], lambda k, p=n.path: join(p, k)
        if n.composite_kind == "router" and n.predicate is not None:  # Guard
            yield from ((n.path, at(k), "guard", []) for k in names)
        elif n.composite_kind == "router":
            routes = [k for k in names if k not in ("selector", "merge")]
            yield from ((at("selector"), at(k), "router_branch", []) for k in routes)
            if "merge" in names:  # build() allows merge only on multi-label routers
                yield from ((at(k), at("merge"), "data", []) for k in routes)
        elif n.composite_kind == "parallel" and "merge" in names:
            yield from ((at(k), at("merge"), "data", []) for k in names if k != "merge")
        elif n.composite_kind in ("sequential", "loop"):
            order = [k for k in ("init", "body", "finalize") if k in names] if n.composite_kind == "loop" else names
            yield from ((at(a), at(b), "data", []) for a, b in pairwise(order))
    for e in spec.edges:
        dst = e.parent if e.step == OUTPUT_STEP else join(e.parent, e.step.split("#")[0])
        by_src: dict[str, list[dict[str, str]]] = {}
        items = e.binding.fields.items() if isinstance(e.binding, FieldMap) else [("", e.binding)]
        for field, expr in items:
            for r in refs(expr):
                src = e.parent if r.source == "input" else join(e.parent, (r.step or "").split("#")[0])
                by_src.setdefault(src, []).append({"target_field": field, "source": _ref(r)} if field else {})
        for d in e.depends_on:
            by_src.setdefault(join(e.parent, d.split("#")[0]), [])
        kind = "field_map" if isinstance(e.binding, FieldMap) else "data"
        for src, maps in by_src.items():
            if src != dst:
                yield src, dst, kind, [m for m in maps if m]


def to_io_graph(spec: WorkflowSpec, trace: WorkflowTrace | None = None) -> dict[str, Any]:
    """Canonical Studio graph; `trace` adds `trace_stats` and edge `fired` flags."""
    kids = _kids(spec)
    parent = {n.path: n.parent for n in spec.nodes}
    ran: dict[str, list[TraceFrame]] = {}
    for f in trace.frames if trace is not None else ():
        ran.setdefault(f.node_path, []).append(f)
    composite = {n.path: n.composite_kind for n in spec.nodes}

    def in_body(path: str) -> bool:  # inside some Loop's `body` subtree
        child, p = path, parent.get(path)
        while p is not None:
            if composite[p] == "loop" and child == join(p, "body"):
                return True
            child, p = p, parent.get(p)
        return False

    nodes = [_node(spec, n, kids[n.path], ran, in_body(n.path)) for n in spec.nodes]
    edges: dict[str, dict[str, Any]] = {}  # by id: duplicates keep the first
    for s, d, kind, maps in _typed_edges(spec, kids):
        eid = f"{kind}:{s}->{d}"
        if eid in edges:
            continue
        hit: bool | None = None
        if trace is not None:
            if kind in ("router_branch", "guard"):
                owner, _, branch = d.rpartition(".")
                hit = any(branch in f.fired_branches for f in ran.get(owner, ()))
            elif kind == "loop_back":  # a second iteration of some item (body frames carry the iteration index)
                hit = any((f.iteration_or_item_index or 0) > 0 for f in ran.get(s, ()))
            else:
                hit = d in ran and (s in ran or s == parent.get(d))
        edges[eid] = {"id": eid, "source": s, "target": d, "edge_kind": kind, "field_mappings": maps, "fired": hit}
    root = spec.nodes[0].class_path.rpartition(":")[2] if spec.nodes else spec.root
    return {"spec_digest": spec.spec_digest, "root": root, "nodes": nodes, "edges": list(edges.values())}


_KNOWLEDGE = "operad.platform.knowledge:"
# Knowledge effects per node (default 1; a search: one per `kinds`): Read is sidecar-only, Ask is ask + one batched read.
_KNOWLEDGE_CALLS = {"KnowledgeRead": 0, "KnowledgeAsk": 2}
MAX_QUESTIONS = 64  # `gateways.MAX_QUESTIONS` per `/v1/decisions` request (importing it here would be circular)
_SERVICE = {f"operad.platform.foundry:{c}" for c in ("PredictNode", "SolveNode", "OfficeNode")}


class Envelope(BaseModel):
    """Static pre-flight bounds of one run: see `execution_envelope`."""

    node_count: int
    max_llm_calls: int
    max_knowledge_calls: int
    max_service_calls: int
    max_hops: int
    per_item: dict[str, list[str]]
    models: list[str]
    bound_databases: list[str]
    has_tools: bool
    has_images: bool
    has_loops: bool
    has_cascades: bool
    has_checkpoints: bool  # an `ApprovalGate`: a run can pause (`WorkflowPaused`)
    pinned_rules_digest: str


def execution_envelope(spec: WorkflowSpec) -> Envelope:
    """$0, deterministic: bounds of one run from the spec alone (nothing is built, imported or executed).

    Calls count effects. A cognitive leaf: 1 LLM call, + `max_tool_rounds` with tools, x 2 when `config` sets
    `max_output_tokens` (each call may retry once on truncation); a `DecisionBatchScorer`: ceil(axes / 64) requests per
    item (<= 64 questions each), path in `per_item["llm"]`. An `operad.platform.knowledge` node: 1 knowledge call, except
    a search with `kinds` (one per kind), `KnowledgeExpand` (2 x `max_docs`), `KnowledgeAsk` (2), `KnowledgeRead` (0);
    + 1 head pin per database a knowledge node pins (once per run). A Foundry `PredictNode` / `SolveNode` /
    `OfficeNode`: 1 service call. A Loop: init + `max_iter` x body + finalize. A Guard or single-label Router:
    selector + its costliest branch; a multi-label Router: all routes. A graph: each child once per traced step; Sequential / Parallel: each child once.
    A Map's item count is input-dependent: its body counts once (per item) and its path is in `per_item[kind]` for
    each call kind (`llm` / `knowledge` / `service`) its body makes; a `max_<kind>_calls` without `per_item[kind]` is
    a hard upper bound. `max_hops`: the most times a loop body can run (nested bounds multiply; 0 without loops).
    `pinned_rules_digest` equals the loaded module's `pinned_rules_digest()`.
    """
    kids = _kids(spec)
    steps = Counter((e.parent, e.step.split("#")[0]) for e in spec.edges)
    per_item: dict[str, set[str]] = {}
    hops = [0]

    def leaf(n: NodeSpec) -> Counter[str]:
        name = n.class_path.rpartition(":")[2]
        if n.class_path == "operad.agents.leaves:DecisionBatchScorer":
            per_item.setdefault("llm", set()).add(n.path)
            return Counter(llm=-(-len(_value(n, "axes")) // MAX_QUESTIONS))
        if n.node_kind == "cognitive":
            retry = 2 if (_value(n, "config") or {}).get("max_output_tokens") else 1
            return Counter(llm=(1 + n.attrs.get("max_tool_rounds", 0)) * retry)
        if n.class_path.startswith(_KNOWLEDGE):
            searches = 2 * _value(n, "max_docs") if name == "KnowledgeExpand" else len(n.attrs.get("kinds") or ()) or 1
            return Counter(knowledge=_KNOWLEDGE_CALLS.get(name, searches))
        return Counter(service=1) if n.class_path in _SERVICE else Counter()

    def calls(n: NodeSpec, mult: int) -> Counter[str]:
        if n.node_kind != "composite":
            return leaf(n)
        loop, graph = n.composite_kind == "loop", n.composite_kind in ("graph", "pattern")
        it = n.attrs["max_iter"] if loop else 1
        if loop:
            hops.append(mult * it)
        sub = {k: calls(c, mult * it if k == "body" else mult) for k, c in kids[n.path].items()}
        sel = kids[n.path].get("selector")
        if n.composite_kind == "router" and (sel is None or "label" in spec.types[sel.output_type].json_schema.get("properties", {})):
            return sub.pop("selector", Counter()) + reduce(or_, sub.values(), Counter())  # Guard / single-label Router
        for kind in sub["body"] if n.composite_kind == "map" else ():
            per_item.setdefault(kind, set()).add(n.path)
        times = {k: steps[n.path, k] if graph else it if k == "body" else 1 for k in sub}
        return sum((Counter({t: v * times[k] for t, v in c.items()}) for k, c in sub.items()), Counter())

    total = calls(spec.nodes[0], 1)
    knowledge = [n for n in spec.nodes if n.class_path.startswith(_KNOWLEDGE)]
    pinned = {n.attrs["database"] for n in knowledge if not n.class_path.endswith(":KnowledgeRead")}
    total["knowledge"] += len(pinned)  # one head pin per database
    return Envelope(
        node_count=len(spec.nodes), max_llm_calls=total["llm"], max_knowledge_calls=total["knowledge"],
        max_service_calls=total["service"], max_hops=max(hops), per_item={k: sorted(v) for k, v in sorted(per_item.items())},
        models=sorted({m for n in spec.nodes if (m := _model(n))}),
        bound_databases=sorted({n.attrs["database"] for n in knowledge}),
        has_tools=any({"tool", "tools"} & n.attrs.keys() for n in spec.nodes),
        has_images=any(t.name == "ImagePart" or "ImagePart" in t.json_schema.get("$defs", {}) for t in spec.types.values()),
        has_loops=any(n.composite_kind == "loop" for n in spec.nodes),
        has_cascades=any(n.class_path == "operad.agents.patterns:ConfidenceCascade" for n in spec.nodes),
        has_checkpoints=any(n.class_path == "operad.core.operators:ApprovalGate" for n in spec.nodes),
        pinned_rules_digest=sha256_hex({n.path: n.pinned_rules for n in spec.nodes if n.pinned_rules}),
    )
