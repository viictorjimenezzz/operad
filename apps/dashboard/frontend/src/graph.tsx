import dagre from "@dagrejs/dagre";
import {
  Background,
  Controls,
  type Edge,
  Handle,
  MarkerType,
  type Node,
  type NodeProps,
  Position,
  ReactFlow,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Brain, Database, GitBranch, Repeat, Workflow, Zap } from "lucide-react";
import { memo, useMemo } from "react";
import type { DecisionStats, GraphNode, IoGraph, Verdict } from "./api";
import { DecisionMini, StackBar, decisionRows } from "./charts";
import { Pill, cx, fmtMs, fmtUsd, leafName } from "./ui";

const W = 240;
const PAD = 14;
const HEAD = 30;

type FlowData = {
  node: GraphNode;
  w: number;
  h: number;
  dim: boolean;
  blamed: boolean;
  focus: boolean;
  live: string | undefined;
  /** Router: the calibrated decision of its selector (the selector leaf or a decision leaf inside it). */
  decision: DecisionStats | undefined;
};
type FlowNode = Node<FlowData>;

const flowId = (path: string) => (path === "" ? "__root__" : path);
const hasDecision = (n: GraphNode) => n.is_decision_leaf || n.decision != null;
const hasBadges = (n: GraphNode) =>
  hasDecision(n) || n.pinned_rules.length > 0 || n.trainable_params.some((p) => p.requires_grad);

function leafHeight(n: GraphNode) {
  return (
    52 +
    (hasBadges(n) ? 22 : 0) +
    (n.decision?.confidence_threshold != null ? 18 : 0) +
    (n.trace_stats ? 20 : 0) +
    (n.trace_stats?.verdicts?.length ? 22 : 0) +
    decisionRows(n.trace_stats?.decision) * 17
  );
}

/** Recursive compound layout: dagre per container, children positioned relative to their parent. */
function layout(graph: IoGraph, live: Record<string, string>, blamed: string[], focus: Set<string> | null) {
  const kids = new Map<string | null, GraphNode[]>();
  const byPath = new Map(graph.nodes.map((n) => [n.path, n]));
  for (const n of graph.nodes) {
    const key = n.parent_path != null && byPath.has(n.parent_path) ? n.parent_path : null;
    kids.set(key, [...(kids.get(key) ?? []), n]);
  }
  const isAncestor = (a: string, b: string) => {
    for (let p = byPath.get(b)?.parent_path; p != null; p = byPath.get(p)?.parent_path)
      if (p === a) return true;
    return false;
  };
  const flowEdges = graph.edges.filter(
    (e) => e.edge_kind !== "contains" && !isAncestor(e.source, e.target) && !isAncestor(e.target, e.source),
  );
  const traced = graph.nodes.some((n) => n.trace_stats);
  const unfired = new Set(
    graph.edges
      .filter((e) => e.fired === false && (e.edge_kind === "router_branch" || e.edge_kind === "guard"))
      .map((e) => e.target),
  );
  const selectorDecision = (router: string) => {
    const sel = router === "" ? "selector" : `${router}.selector`;
    return graph.nodes.find(
      (m) => (m.path === sel || m.path.startsWith(`${sel}.`)) && m.trace_stats?.decision,
    )?.trace_stats?.decision;
  };

  const size = new Map<string, { w: number; h: number }>();
  const pos = new Map<string, { x: number; y: number }>();

  function place(parent: GraphNode | null, members: GraphNode[]) {
    const g = new dagre.graphlib.Graph();
    g.setGraph({ rankdir: "TB", nodesep: 22, ranksep: 34, marginx: 0, marginy: 0 });
    g.setDefaultEdgeLabel(() => ({}));
    const ids = new Set(members.map((m) => m.path));
    for (const m of members) {
      const inner = kids.get(m.path);
      if (inner?.length) place(m, inner);
      else size.set(m.path, { w: W, h: leafHeight(m) });
      g.setNode(flowId(m.path), { width: size.get(m.path)?.w ?? W, height: size.get(m.path)?.h ?? 60 });
    }
    const lift = (p: string): string | null => {
      for (let cur: string | null | undefined = p; cur != null; cur = byPath.get(cur)?.parent_path)
        if (ids.has(cur)) return cur;
      return null;
    };
    let linked = false;
    for (const e of flowEdges) {
      if (e.edge_kind === "loop_back") continue;
      const s = lift(e.source);
      const t = lift(e.target);
      if (s != null && t != null && s !== t) {
        g.setEdge(flowId(s), flowId(t));
        linked = true;
      }
    }
    if (!linked && parent?.composite_kind === "sequential")
      members.slice(1).forEach((m, i) => g.setEdge(flowId(members[i]?.path ?? ""), flowId(m.path)));
    dagre.layout(g);
    const top = parent ? HEAD + PAD : 0;
    const left = parent ? PAD : 0;
    for (const m of members) {
      const p = g.node(flowId(m.path));
      const s = size.get(m.path) ?? { w: W, h: 60 };
      pos.set(m.path, { x: p.x - s.w / 2 + left, y: p.y - s.h / 2 + top });
    }
    if (parent) {
      const gw = g.graph().width ?? W;
      const gh = g.graph().height ?? 60;
      // headroom for the header badges: loop iterations/converged, router selector decision bar
      const extra =
        parent.trace_stats?.iterations != null
          ? 140
          : parent.composite_kind === "router" && selectorDecision(parent.path)
            ? 160
            : 40;
      size.set(parent.path, { w: Math.max(gw + 2 * PAD, W + 2 * PAD + extra), h: gh + HEAD + 2 * PAD });
    }
  }
  place(null, kids.get(null) ?? []);

  const nodes: FlowNode[] = [];
  const visit = (n: GraphNode) => {
    const s = size.get(n.path) ?? { w: W, h: 60 };
    const group = (kids.get(n.path)?.length ?? 0) > 0;
    const parent = n.parent_path != null && byPath.has(n.parent_path) ? flowId(n.parent_path) : undefined;
    nodes.push({
      id: flowId(n.path),
      type: group ? "container" : "leaf",
      position: pos.get(n.path) ?? { x: 0, y: 0 },
      ...(parent ? { parentId: parent } : {}),
      style: { width: s.w, height: s.h },
      data: {
        node: n,
        w: s.w,
        h: s.h,
        dim: n.parent_path != null && (unfired.has(n.path) || (traced && !n.trace_stats)),
        blamed: blamed.includes(n.path),
        focus: !!focus?.has(n.path),
        live: live[n.path],
        decision: n.composite_kind === "router" ? (selectorDecision(n.path) ?? undefined) : undefined,
      },
    });
    for (const c of kids.get(n.path) ?? []) visit(c);
  };
  for (const r of kids.get(null) ?? []) visit(r);

  const edges: Edge[] = flowEdges.map((e) => {
    const off = e.fired === false;
    const back = e.edge_kind === "loop_back";
    const color = off
      ? "var(--color-muted-2)"
      : back
        ? "var(--color-algo)"
        : e.fired
          ? "var(--color-accent)"
          : "var(--color-border-strong)";
    const label =
      e.field_mappings.map((m) => m.target_field).join(", ") ||
      (e.edge_kind === "router_branch" || e.edge_kind === "guard" || back
        ? e.edge_kind.replace("_", " ")
        : "");
    return {
      id: e.id,
      source: flowId(e.source),
      target: flowId(e.target),
      type: back ? "default" : "smoothstep",
      label: label.length > 32 ? `${label.slice(0, 31)}…` : label || undefined,
      labelStyle: { fill: "var(--color-muted)", fontSize: 10 },
      labelBgStyle: { fill: "var(--color-bg-1)" },
      style: {
        stroke: color,
        strokeWidth: e.fired ? 1.8 : 1.2,
        opacity: off ? 0.35 : 1,
        ...(off || back ? { strokeDasharray: "5 4" } : {}),
      },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
    } satisfies Edge;
  });
  return { nodes, edges };
}

const handles = (
  <>
    <Handle type="target" position={Position.Top} className="!opacity-0" />
    <Handle type="source" position={Position.Bottom} className="!opacity-0" />
  </>
);

function Stats({ n }: { n: GraphNode }) {
  const t = n.trace_stats;
  if (!t) return null;
  return (
    <div className="flex items-center gap-2 font-mono text-[10px] text-muted">
      <span className={cx("h-1.5 w-1.5 rounded-full", t.status === "error" ? "bg-err" : "bg-ok")} />
      {t.executions > 1 && <span>×{t.executions}</span>}
      <span>{fmtMs(t.latency_ms)}</span>
      <span>{fmtUsd(t.cost_microusd)}</span>
      {t.cached_input_tokens > 0 && <span title="cached input tokens">⚡{t.cached_input_tokens}</span>}
      {t.citations_minted > 0 && <span className="text-ok">[C]{t.citations_minted}</span>}
    </div>
  );
}

function PinBadge({ n }: { n: GraphNode }) {
  if (!n.pinned_rules.length) return null;
  return (
    <Pill
      tone="warn"
      title={`sha256 ${n.pinned_rules_sha256 ?? "–"}\n\n${n.pinned_rules.map((r) => `• ${r}`).join("\n")}`}
    >
      🔒 {n.pinned_rules.length} pinned
    </Pill>
  );
}

const vNum = (v: Verdict) => (v.iteration == null ? "–" : v.iteration + 1); // 1-based, like the loop badge
const vTitle = (v: Verdict) =>
  [
    `iteration ${vNum(v)}: ${v.ok ? "sufficient" : "not sufficient"}`,
    v.missing_bridge && `missing: ${v.missing_bridge}`,
    v.next_query && `next query: ${v.next_query}`,
  ]
    .filter(Boolean)
    .join("\n");

/** Per-iteration ✓/✗ of a loop-body auditor leaf. */
export function VerdictChip({ v }: { v: Verdict }) {
  return (
    <Pill tone={v.ok ? "ok" : "err"} title={vTitle(v)}>
      <span data-testid="verdict" data-ok={v.ok}>
        #{vNum(v)} {v.ok ? "✓" : "✗"}
      </span>
    </Pill>
  );
}

function Verdicts({ vs }: { vs: Verdict[] }) {
  return (
    <div className="flex items-center gap-1 overflow-hidden">
      {vs.slice(0, 8).map((v, i) => (
        <VerdictChip key={i} v={v} />
      ))}
    </div>
  );
}

function LoopBadges({ n }: { n: GraphNode }) {
  const t = n.trace_stats;
  if (n.composite_kind !== "loop" || t?.iterations == null) return null;
  return (
    <span className="flex shrink-0 items-center gap-1" data-testid="loop-badge">
      <Pill tone="algo" title="iterations run / max_iter">
        {t.iterations}/{n.loop?.max_iter ?? "?"} iter
      </Pill>
      {t.converged === false ? (
        <Pill tone="warn" title="`until` never held: stopped at max_iter">
          max_iter hit
        </Pill>
      ) : (
        <Pill tone="ok">converged</Pill>
      )}
    </span>
  );
}

const ICON = { cognitive: Brain, platform: Database, transform: Zap, composite: Workflow };

const LeafNode = memo(({ data }: NodeProps<FlowNode>) => {
  const { node: n, dim, blamed, focus, live } = data;
  const decision = hasDecision(n);
  const Icon = ICON[n.node_kind];
  const threshold = n.decision?.confidence_threshold;
  const grads = n.trainable_params.filter((p) => p.requires_grad).length;
  return (
    <div
      className={cx(
        "flex h-full flex-col gap-1 overflow-hidden rounded-md border px-2.5 py-2 text-left [&>*]:shrink-0",
        decision ? "border-accent/70 bg-accent-dim/40" : "border-border-strong bg-bg-2",
        n.node_kind === "transform" && "border-dashed",
        dim && "border-dashed opacity-35",
        blamed && "ring-2 ring-err",
        focus && "ring-2 ring-accent/80",
        live === "running" && "animate-pulse ring-2 ring-accent",
        n.trace_stats?.status === "error" && "border-err",
      )}
      data-blamed={blamed || undefined}
    >
      {handles}
      <div className="flex items-center gap-1.5">
        <Icon size={12} className={decision ? "text-accent" : "text-muted"} />
        <span className="min-w-0 flex-1 truncate text-xs font-semibold" title={n.path || n.name}>
          {n.name || leafName(n.class)}
        </span>
        {n.node_kind === "transform" && <Pill tone="ok">$0</Pill>}
        {n.node_kind === "cognitive" && n.model && (
          <Pill tone="algo" title={n.model}>
            {n.model.split("/").pop()}
          </Pill>
        )}
        {n.node_kind === "platform" && <Pill title={n.class}>knowledge</Pill>}
      </div>
      <div
        className="truncate font-mono text-[10px] text-muted"
        title={`${n.class}: ${n.input_type} → ${n.output_type}`}
      >
        {leafName(n.class)} · {n.input_type} → {n.output_type}
      </div>
      {hasBadges(n) && (
        <div className="flex items-center gap-1 overflow-hidden">
          {decision && (
            <Pill tone="accent" title={(n.decision?.criteria ?? []).join("\n")}>
              s1 · {(n.decision?.axes ?? []).join(" / ") || "decision"}
            </Pill>
          )}
          <PinBadge n={n} />
          {grads > 0 && (
            <Pill tone="algo" title={n.trainable_params.map((p) => `${p.name} (${p.kind})`).join("\n")}>
              ∇ {grads}
            </Pill>
          )}
        </div>
      )}
      {threshold != null && (
        <div className="flex items-center gap-1.5 text-[10px] text-muted" title="confidence threshold">
          <div className="relative h-1.5 flex-1 rounded bg-bg-3">
            <div
              className="absolute inset-y-0 left-0 rounded bg-accent/70"
              style={{ width: `${threshold * 100}%` }}
            />
          </div>
          <span className="font-mono">≥{threshold.toFixed(2)}</span>
        </div>
      )}
      {n.trace_stats?.decision && <DecisionMini d={n.trace_stats.decision} />}
      {n.trace_stats?.verdicts?.length ? <Verdicts vs={n.trace_stats.verdicts} /> : null}
      <Stats n={n} />
    </div>
  );
});

const GroupNode = memo(({ data }: NodeProps<FlowNode>) => {
  const { node: n, dim, blamed, focus, live, decision } = data;
  const kind = n.composite_kind ?? "composite";
  const fired = new Set(n.trace_stats?.fired_branches ?? []);
  return (
    <div
      className={cx(
        "h-full rounded-lg border bg-bg-1/60",
        kind === "loop" ? "border-dashed border-algo/60" : "border-border-strong",
        kind === "map" && "shadow-[5px_5px_0_-1px_var(--color-bg-3),10px_10px_0_-2px_var(--color-bg-2)]",
        kind === "router" && "border-warn/50",
        dim && "opacity-35",
        blamed && "ring-2 ring-err",
        focus && "ring-2 ring-accent/60",
        live === "running" && "ring-1 ring-accent",
      )}
    >
      {handles}
      <div className="flex h-[30px] items-center gap-1.5 overflow-hidden px-2.5">
        {kind === "loop" ? (
          <Repeat size={12} className="shrink-0 text-algo" />
        ) : kind === "router" ? (
          <GitBranch size={12} className="shrink-0 text-warn" />
        ) : (
          <Workflow size={12} className="shrink-0 text-muted" />
        )}
        <span className="whitespace-nowrap text-[10px] font-semibold uppercase tracking-wider text-muted">
          {kind === "loop" && n.loop ? `Loop ≤${n.loop.max_iter}` : kind}
          {kind === "map" && n.map ? ` ∥${n.map.concurrency ?? "∞"}` : ""}
        </span>
        <LoopBadges n={n} />
        <span className="min-w-0 truncate text-xs font-semibold" title={n.path || n.name}>
          {n.name || leafName(n.class)}
        </span>
        {n.loop?.until && (
          <span className="truncate font-mono text-[10px] text-algo" title={n.loop.until}>
            until {n.loop.until}
          </span>
        )}
        {n.router_branches.map((b) => (
          <Pill
            key={b}
            tone={fired.has(b) ? "accent" : "neutral"}
            className={n.trace_stats && !fired.has(b) ? "opacity-40" : ""}
          >
            {b}
          </Pill>
        ))}
        <span className="flex-1" />
        {decision && (
          <span className="w-36 shrink-0" title="selector decision (calibrated)">
            <StackBar labels={[...decision.labels].sort((a, b) => b.mean_p - a.mean_p)} />
          </span>
        )}
        <PinBadge n={n} />
        <Stats n={n} />
      </div>
    </div>
  );
});

const NO_LIVE: Record<string, string> = {};
const NO_BLAME: string[] = [];
const nodeTypes = { leaf: LeafNode, container: GroupNode };

export function WorkflowGraph({
  graph,
  live = NO_LIVE,
  blamed = NO_BLAME,
  focus = null,
  onSelect,
  className = "h-[520px]",
}: {
  graph: IoGraph;
  live?: Record<string, string>;
  blamed?: string[];
  /** Nodes that executed in the selected Map/Loop item (highlighted). */
  focus?: Set<string> | null;
  onSelect?: (n: GraphNode) => void;
  className?: string;
}) {
  const { nodes, edges } = useMemo(() => layout(graph, live, blamed, focus), [graph, live, blamed, focus]);
  return (
    <div className={cx("rounded-md border border-border bg-bg", className)} data-testid="graph">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        colorMode="dark"
        fitView
        minZoom={0.1}
        nodesDraggable={false}
        nodesConnectable={false}
        onNodeClick={(_, n) => onSelect?.((n as FlowNode).data.node)}
      >
        <Background gap={20} color="var(--color-bg-3)" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
