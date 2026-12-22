// Typed client for the unified Studio backend.
// Contract: .conductor/foundry-workflows/design/studio-api-wave2.md

export type NodeKind = "cognitive" | "platform" | "transform" | "composite";
export type CompositeKind = "sequential" | "parallel" | "router" | "map" | "loop" | "pattern" | "graph";
export type EdgeKind = "contains" | "data" | "field_map" | "router_branch" | "guard" | "loop_back";
export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };

export interface TraceStats {
  executions: number;
  status: string;
  latency_ms: number;
  cost_microusd: number;
  cached_input_tokens: number;
  citations_minted: number;
  fired_branches: string[];
}

export interface GraphNode {
  path: string;
  parent_path: string | null;
  name: string;
  class: string;
  node_kind: NodeKind;
  composite_kind: CompositeKind | null;
  input_type: string;
  output_type: string;
  model: string | null;
  is_decision_leaf: boolean;
  decision: { axes?: string[]; criteria?: string[]; confidence_threshold?: number } | null;
  pinned_rules: string[];
  pinned_rules_sha256: string | null;
  trainable_params: { name: string; kind: string; requires_grad: boolean }[];
  loop: { max_iter: number; until: string | null } | null;
  map: { concurrency: number | null } | null;
  router_branches: string[];
  trace_stats: TraceStats | null;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  edge_kind: EdgeKind;
  field_mappings: { target_field: string; source: string }[];
  fired: boolean | null;
}

export interface IoGraph {
  spec_digest: string;
  root: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface WorkflowRow {
  name: string;
  digest: string;
  aliases: { draft?: string; stable?: string };
  root: string;
  nodes: number;
  created_at: string | number;
}

export interface WorkflowDetail {
  spec: Json;
  graph: IoGraph;
  mermaid: string;
}

export interface RunSummary {
  run_id: string;
  digest: string;
  name: string;
  status: string;
  started_at: string | number;
  latency_ms: number | null;
  cost_microusd: number | null;
  cached_input_tokens: number | null;
  citations: number | null;
}

export interface RunDetail extends RunSummary {
  output: Json;
  error: string | null;
}

export interface TraceFrame {
  node_path: string;
  node_kind: NodeKind;
  composite_kind: CompositeKind | null;
  node_class: string;
  iteration_or_item_index: number | null;
  input_dump: Json;
  output_dump: Json;
  rendered_prompt: string | null;
  model: string | null;
  minted_citations: string[];
  cost_microusd: number;
  input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  started_at: number;
  status: "ok" | "error";
  error: string | null;
  fired_branches: string[];
  unfired_branches: string[];
}

export type VerbatimWindow = string | { text: string; offset?: number; total_chars?: number };

export interface Citation {
  alias: string;
  handle: string;
  title: string;
  section_path: string | null;
  receipt: string;
  window: VerbatimWindow | null;
  quote_verified: boolean | null;
  conflict: string | null;
}

export interface Pin {
  database_id: string;
  publication_id: string;
  revision: string;
  source_snapshot_sha256: string;
}

export interface RunTrace {
  run_id: string;
  digest: string;
  status: string;
  totals: {
    latency_ms: number;
    cost_microusd: number;
    budget_cap_microusd: number | null;
    input_tokens: number;
    cached_input_tokens: number;
    output_tokens: number;
  };
  frames: TraceFrame[];
  graph: IoGraph;
  citations: Citation[];
  grounding_audit: {
    verified_markers: string[];
    unverified_markers: string[];
    quote_mismatches: { alias: string; quote: string }[];
    veto: boolean;
  };
  pinned_snapshots: Pin[];
}

export interface RunEvent {
  run_id: string;
  node_path: string;
  node_kind: NodeKind;
  status: string;
  latency_ms: number | null;
  cost_microusd: number | null;
}

export interface Job {
  status: string;
  events: Json[];
  result: Json;
}

export interface Health {
  ok: boolean;
  version: string;
  gateways_url: string | null;
  knowledge_url: string | null;
}

export interface CassetteEntry {
  key: string;
  kind: string;
  response_preview: string;
}

/** Non-2xx response; `status === 501` means the optional optimizer stack is absent. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`${status}: ${detail}`);
  }
}

async function req<T>(path: string, body?: unknown): Promise<T> {
  const init: RequestInit =
    body === undefined
      ? {}
      : { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) };
  const res = await fetch(`/api${path}`, init);
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const d = data?.detail;
    throw new ApiError(res.status, typeof d === "string" ? d : JSON.stringify(d ?? res.statusText));
  }
  return data as T;
}

const q = encodeURIComponent;

export const api = {
  health: () => req<Health>("/health"),
  workflows: () => req<WorkflowRow[]>("/workflows"),
  workflow: (digest: string) => req<WorkflowDetail>(`/workflows/${q(digest)}`),
  fromIntent: (body: { goal: string; knowledge: string[]; name?: string }) =>
    req<{ name: string; digest: string; graph: IoGraph }>("/workflows/from_intent", body),
  startRun: (digest: string, body: { input: Json; max_cost_microusd?: number }) =>
    req<{ run_id: string }>(`/workflows/${q(digest)}/runs`, body),
  startFit: (digest: string) => req<{ job_id: string }>(`/workflows/${q(digest)}/fit`, {}),
  runs: () => req<RunSummary[]>("/runs"),
  run: (id: string) => req<RunDetail>(`/runs/${q(id)}`),
  trace: (id: string) => req<RunTrace>(`/runs/${q(id)}/trace`),
  blame: (id: string) => req<Json>(`/runs/${q(id)}/blame`, {}),
  repair: (id: string) => req<{ job_id: string }>(`/runs/${q(id)}/repair`, {}),
  job: (id: string) => req<Job>(`/jobs/${q(id)}`),
  benchmarks: () => req<Json>("/benchmarks"),
  cassettes: () => req<Json>("/cassettes"),
  cassette: (name: string) => req<CassetteEntry[] | { entries: CassetteEntry[] }>(`/cassettes/${q(name)}`),
};

export const runEventsUrl = (id: string) => `/api/runs/${q(id)}/events`;

/** Read a key from an untyped JSON object (job results, blame verdicts, scorecards). */
export const pick = (o: Json | undefined, ...keys: string[]): Json | undefined => {
  for (const k of keys) {
    if (o && typeof o === "object" && !Array.isArray(o) && o[k] !== undefined) return o[k];
  }
  return undefined;
};

export const TERMINAL = new Set(["ok", "done", "finished", "succeeded", "error", "failed", "cancelled"]);
