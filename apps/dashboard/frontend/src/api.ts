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
  decision?: DecisionStats | null;
  /** Loops: most iterations any execution ran; `converged: false` = `until` never held (max_iter hit). */
  iterations?: number | null;
  converged?: boolean | null;
  /** Loop-body leaves producing a boolean `sufficient` / `ok` (e.g. a hop auditor): one per execution. */
  verdicts?: Verdict[] | null;
}

export interface Verdict {
  iteration: number | null;
  ok: boolean;
  next_query?: string;
  missing_bridge?: string;
}

export interface LabelP {
  label: string;
  mean_p: number;
}

/** `trace_stats.decision`: calibrated label probabilities aggregated over a decision leaf's frames. */
export interface DecisionStats {
  n: number;
  escalations: number;
  mean_confidence: number;
  mean_entropy: number;
  labels: LabelP[];
  axes?: { axis: string; labels: LabelP[]; escalations: number }[];
}

export interface NodeParam {
  value: Json;
  kind: string | null;
  requires_grad: boolean;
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
  /** Enriched node parameters from `GET /api/workflows/{digest}`. */
  role?: string | null;
  task?: string | null;
  rules?: string[] | null;
  examples?: Json[] | null;
  config?: Record<string, Json> | null;
  requires_grad?: string[];
  params?: Record<string, NodeParam>;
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
  envelope: Envelope | null; // null: the envelope could not bound this spec
  created_at: string | number;
}

/** Static pre-flight bounds of one run (`operad.ir.views.execution_envelope`); the fields the rail shows. */
export interface Envelope {
  max_llm_calls: number;
  max_knowledge_calls: number;
  max_service_calls: number;
  max_hops: number;
  /** call kind (`llm` / `knowledge` / `service`) -> paths whose calls of that kind repeat per input item */
  per_item: Partial<Record<"llm" | "knowledge" | "service", string[]>>;
  models: string[];
  has_loops: boolean;
  has_cascades: boolean;
}

export interface WorkflowDetail {
  name?: string;
  spec: Json;
  graph: IoGraph;
  mermaid: string;
  input_schema?: Record<string, Json>;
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
  tenant?: string | null;
  caller_scope?: string | null;
  /** Set while `status` is "paused": the `ApprovalGate` the run waits at. */
  checkpoint?: Checkpoint | null;
}

export interface Checkpoint {
  checkpoint_id: string;
  node_path: string;
  prompt: string;
  payload: Json;
}

export interface RunDetail extends RunSummary {
  output: Json;
  error: string | null;
}

export interface ToolCallRecord {
  id?: string;
  name?: string;
  arguments?: Json;
  result?: Json;
  output?: Json;
  error?: string | null;
  [k: string]: Json | undefined;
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
  tool_calls?: ToolCallRecord[];
  minted_citations: string[];
  cost_microusd: number;
  input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  started_at: number;
  status: "ok" | "error" | "paused";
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

export interface JobMeta {
  digest?: string;
  workflow_name?: string;
  mode?: "quality" | "pareto";
  run_id?: string;
  steps?: number;
}

export interface Job {
  job_id: string;
  kind: "repair" | "fit";
  status: string;
  created_at?: number | null;
  finished_at?: number | null;
  meta?: JobMeta;
  events?: Json[];
  event_count?: number;
  result: Json;
  error?: string | null;
}

export interface RunRating {
  run_id: string;
  score: number | null;
  note: string;
  tags?: string[];
  created_at: number | null;
}

/** Facts every finished repair/fit job result carries (beside its RepairReport / FitReport fields). */
export interface JobFacts {
  pinned_rules: { intact: boolean; before: Record<string, string>; after: Record<string, string> };
  delta: { metric: "canary" | "val"; before: number | null; after: number | null };
  grounding_vetoes: number | null;
  cost_spent_microusd: number;
  cap_microusd: number;
}

/** `operad.eval.stats.Bootstrap` (paired bootstrap of a candidate vs a reference). */
export interface Bootstrap {
  mean_delta: number;
  ci_low: number;
  ci_high: number;
  p_ge_zero: number;
  n: number;
  verdict: string;
}

export interface KnowledgeDb {
  id: string;
  tables: string[];
}

export interface BenchArm {
  arm: string;
  n: number;
  primary_mean: number | null;
  by_stratum: Record<string, number>;
  citation_grounding_rate: number | null;
  mean_cost_microusd: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  secondary: Record<string, number>;
  errors: number | null;
  /** The arm's own primary metric: `by_stratum` is in it (`primary_mean` is re-keyed to the suite's). */
  metric: string | null;
  source: string;
}

/** One `fit_quality.<suite>.json` / `pareto_fit.<suite>.json` optimizer run. */
export interface BenchFit {
  mode: "quality" | "pareto";
  steps: number | null;
  source: string;
  val_history: number[];
  vs: Record<string, Bootstrap | null>;
  live_spend_microusd: number | null;
  leaks: number | null;
  chosen?: string | null;
  diffs?: string[];
  /** A quality fit that reverted to the seed, and why. */
  abstained?: boolean | null;
  abstain_reason?: string | null;
  /** A `*.blocked.json` record: the fit produced no result, for this reason (e.g. "0 proposals in 8 steps"). */
  blocked?: string;
}

export interface BenchSuite {
  suite: string;
  split: string;
  primary_metric: string | null;
  gate_metric: string | null;
  arms: BenchArm[];
  fits: BenchFit[];
}

export interface Gate {
  gate: number;
  target: string;
  status: "pass" | "fail" | "pending";
  /** `threshold`: what the criterion is held to; `evidence`: the result files it is derived from (relative paths). */
  checks: { label: string; value: Json; ok: boolean | null; threshold: string | null; evidence: string[] }[];
}

export interface Benchmarks {
  suites: BenchSuite[];
  gates: Gate[];
  errors?: { file: string; error: string }[];
}

/** `operad.optim.blamer.BlameVerdict`; every kind but `node` is an honest abstention. */
export interface BlameVerdict {
  kind: "node" | "data_gap" | "control_flow" | "external_service" | "no_fault";
  target_paths: string[];
  targeted_critiques: Record<string, string>;
  failure_tag: string;
  rationale: string;
  severity: number;
}

export interface RepairBody {
  run_id?: string;
  blame?: BlameVerdict;
  critique: string;
  expected?: string;
  canary_run_ids?: string[];
  max_cost_microusd?: number;
  trainable?: string[];
}

export interface FitBody {
  train_run_ids: string[];
  val_run_ids: string[];
  expected?: Record<string, Json>;
  critique?: string;
  draft_rubric?: boolean;
  mode: "quality" | "pareto";
  steps: number;
  max_cost_microusd?: number;
  trainable?: string[];
}

export interface Health {
  ok: boolean;
  version: string;
  gateways_url: string | null;
  knowledge_url: string | null;
}

export interface CassetteEntry {
  key: string;
  kind: string | null;
  model?: string | null;
  cost_microusd?: number | null;
  latency_ms?: number | null;
  request?: Json;
  response?: Json;
  response_preview: string;
}

export interface CassetteOption {
  path: string;
  mode: "replay" | "record_missing";
}

export interface ResumeOptions {
  approved: boolean;
  comment?: string;
  override?: Record<string, Json>;
}

/** Non-2xx response (`detail`: the backend's error message; a `/workflows/v1` ErrorResponse's `message`). */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`${status}: ${detail}`);
  }
}

async function req<T>(
  path: string,
  body?: unknown,
  base = "/api",
  headers: Record<string, string> = {},
): Promise<T> {
  const init: RequestInit =
    body === undefined
      ? { headers }
      : {
          method: "POST",
          headers: { "content-type": "application/json", ...headers },
          // a string is already JSON text (bundle import: a JS parse/stringify turns `1.0` into `1`, breaking the digest)
          body: typeof body === "string" ? body : JSON.stringify(body),
        };
  const res = await fetch(`${base}${path}`, init);
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const d = data?.detail ?? data?.message;
    throw new ApiError(res.status, typeof d === "string" ? d : JSON.stringify(d ?? res.statusText));
  }
  return data as T;
}

const q = encodeURIComponent;

/** The headers that identify a run's owner to `/workflows/v1` (a run is visible only to its tenant + caller scope). */
const owner = (r: RunSummary): Record<string, string> => ({
  ...(r.tenant ? { "X-Uthereal-Tenant": r.tenant } : {}),
  ...(r.caller_scope ? { "X-Uthereal-Caller-Scope": r.caller_scope } : {}),
});

export const api = {
  health: () => req<Health>("/health"),
  workflows: () => req<WorkflowRow[]>("/workflows"),
  importBundle: (bundleJson: string) =>
    req<{ name: string; digest: string }>("/workflows/import", bundleJson),
  workflow: (digest: string) => req<WorkflowDetail>(`/workflows/${q(digest)}`),
  promote: (name: string, body: { ref: string; to?: string }) =>
    req<{ name: string; digest: string }>(`/workflows/${q(name)}/promote`, { to: "stable", ...body }),
  fromIntent: (body: { goal: string; knowledge: string[]; name?: string }) =>
    req<{ name: string; digest: string; graph: IoGraph }>("/workflows/from_intent", body),
  startRun: (digest: string, body: { input: Json; max_cost_microusd?: number; cassette?: CassetteOption }) =>
    req<{ run_id: string }>(`/workflows/${q(digest)}/runs`, body),
  startFit: (digest: string, body: FitBody) => req<{ job_id: string }>(`/workflows/${q(digest)}/fit`, body),
  draftRubric: (digest: string, body: { run_ids: string[]; expected?: Record<string, Json> }) =>
    req<{ rubric: string }>(`/workflows/${q(digest)}/draft_rubric`, body),
  runs: () => req<RunSummary[]>("/runs"),
  run: (id: string) => req<RunDetail>(`/runs/${q(id)}`),
  trace: (id: string) => req<RunTrace>(`/runs/${q(id)}/trace`),
  framePrompt: (id: string, index: number) =>
    req<{ full_prompt: string | null }>(`/runs/${q(id)}/frames/${index}/prompt`),
  getRating: (id: string) => req<RunRating>(`/runs/${q(id)}/rating`),
  rateRun: (id: string, body: { score: number; note?: string; tags?: string[] }) =>
    req<RunRating>(`/runs/${q(id)}/rating`, body),
  blame: (id: string, body: RepairBody) => req<BlameVerdict>(`/runs/${q(id)}/blame`, body),
  repair: (id: string, body: RepairBody) => req<{ job_id: string }>(`/runs/${q(id)}/repair`, body),
  /** Decide a paused run's checkpoint (Foundry `/workflows/v1`) as its owner: the run continues under the same id.
   * The Idempotency-Key (run, checkpoint, decision payload) makes a repeated click replay the first answer. */
  resume: (r: RunSummary, decision: boolean | ResumeOptions) => {
    const body: ResumeOptions = typeof decision === "boolean" ? { approved: decision } : decision;
    const payload = {
      approved: body.approved,
      ...(body.comment?.trim() ? { comment: body.comment.trim() } : {}),
      ...(body.override && Object.keys(body.override).length ? { override: body.override } : {}),
    };
    const keySuffix = `${payload.approved}:${payload.comment ?? ""}:${JSON.stringify(payload.override ?? null)}`;
    return req<{ run_id: string; status: string }>(`/workflows/v1/runs/${q(r.run_id)}/resume`, payload, "", {
      ...owner(r),
      "Idempotency-Key": `${r.run_id}:${r.checkpoint?.checkpoint_id}:${keySuffix}`.slice(0, 200),
    });
  },
  /** A paused run's checkpoint with the citations bound so far (Foundry `RunResult`), read as its owner. */
  checkpoint: (r: RunSummary) =>
    req<{ checkpoint: (Checkpoint & { citations: Citation[] }) | null }>(
      `/workflows/v1/runs/${q(r.run_id)}`,
      undefined,
      "",
      owner(r),
    ),
  jobs: (kind?: "fit" | "repair") => req<Job[]>(kind ? `/jobs?kind=${q(kind)}` : "/jobs"),
  job: (id: string) => req<Job>(`/jobs/${q(id)}`),
  benchmarks: () => req<Benchmarks>("/benchmarks"),
  knowledgeDatabases: () => req<KnowledgeDb[]>("/knowledge/databases"),
  cassettes: () => req<Json>("/cassettes"),
  cassette: (name: string) => req<CassetteEntry[] | { entries: CassetteEntry[] }>(`/cassettes/${q(name)}`),
};

export const runEventsUrl = (id: string) => `/api/runs/${q(id)}/events`;
export const jobEventsUrl = (id: string) => `/api/jobs/${q(id)}/events`;
export const blobUrl = (sha256: string) => `/api/blobs/${q(sha256)}`;

/** Read a key from an untyped JSON object (job results, blame verdicts, scorecards). */
export const pick = (o: Json | undefined, ...keys: string[]): Json | undefined => {
  for (const k of keys) {
    if (o && typeof o === "object" && !Array.isArray(o) && o[k] !== undefined) return o[k];
  }
  return undefined;
};

export const TERMINAL = new Set([
  "ok",
  "done",
  "finished",
  "succeeded",
  "error",
  "failed",
  "cancelled",
  "rejected",
]);
