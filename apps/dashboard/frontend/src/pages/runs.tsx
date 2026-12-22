import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Wrench } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ApiError,
  type GraphNode,
  type RunEvent,
  type RunTrace,
  TERMINAL,
  type TraceFrame,
  api,
  runEventsUrl,
} from "../api";
import { EvidenceDrawer, OutputView, verdict } from "../citations";
import { WorkflowGraph } from "../graph";
import { RepairDrawer } from "../repair";
import {
  Button,
  Card,
  DataTable,
  Drawer,
  ErrorBox,
  JsonView,
  PageTitle,
  Pill,
  Query,
  Stat,
  StatusPill,
  cx,
  fmtMs,
  fmtTime,
  fmtUsd,
  short,
} from "../ui";

export function RunsPage() {
  const nav = useNavigate();
  const q = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: 5000 });
  return (
    <>
      <PageTitle>Runs</PageTitle>
      <Query q={q}>
        {(rows) => (
          <DataTable
            rows={rows}
            onRowClick={(r) => nav(`/runs/${r.run_id}`)}
            empty="No runs yet. Start one from a workflow."
            columns={[
              {
                key: "run_id",
                label: "Run",
                render: (r) => <span className="font-mono">{short(r.run_id, 12)}</span>,
              },
              { key: "name", label: "Workflow", render: (r) => <b>{r.name}</b> },
              { key: "status", label: "Status", render: (r) => <StatusPill status={r.status} /> },
              { key: "started_at", label: "Started", render: (r) => fmtTime(r.started_at) },
              { key: "latency_ms", label: "Latency", render: (r) => fmtMs(r.latency_ms) },
              { key: "cost_microusd", label: "Cost", render: (r) => fmtUsd(r.cost_microusd) },
              { key: "cached_input_tokens", label: "Cached tok" },
              { key: "citations", label: "Citations" },
              {
                key: "digest",
                label: "Digest",
                render: (r) => <span className="font-mono text-muted">{short(r.digest)}</span>,
              },
            ]}
          />
        )}
      </Query>
    </>
  );
}

const KIND_BAR: Record<string, string> = {
  cognitive: "bg-algo/70",
  platform: "bg-accent/70",
  transform: "bg-ok/60",
  composite: "bg-bg-3",
};
const MAX_FRAMES = 400;

function Timeline({ frames, onPick }: { frames: TraceFrame[]; onPick: (f: TraceFrame) => void }) {
  if (!frames.length) return <div className="text-xs text-muted">No frames.</div>;
  const sorted = [...frames].sort((a, b) => a.started_at - b.started_at);
  const t0 = sorted[0]?.started_at ?? 0;
  const span = Math.max(...sorted.map((f) => f.started_at - t0 + f.latency_ms / 1000), 1e-3);
  return (
    <div className="space-y-px">
      {sorted.slice(0, MAX_FRAMES).map((f, i) => (
        <button
          key={i}
          type="button"
          onClick={() => onPick(f)}
          className="grid w-full grid-cols-[minmax(0,14rem)_1fr_10rem] items-center gap-2 rounded px-1 text-left text-[11px] hover:bg-bg-2"
        >
          <span className="truncate font-mono" title={f.node_path}>
            {f.node_path || "(root)"}
            {f.iteration_or_item_index != null && (
              <span className="text-muted-2"> #{f.iteration_or_item_index}</span>
            )}
          </span>
          <span className="relative h-3">
            <span
              className={cx(
                "absolute inset-y-0 rounded-sm",
                f.status === "error" ? "bg-err" : KIND_BAR[f.node_kind],
              )}
              style={{
                left: `${((f.started_at - t0) / span) * 100}%`,
                width: `${Math.max((f.latency_ms / 1000 / span) * 100, 0.4)}%`,
              }}
            />
          </span>
          <span className="text-right font-mono text-muted">
            {fmtMs(f.latency_ms)} · {fmtUsd(f.cost_microusd)}
          </span>
        </button>
      ))}
      {sorted.length > MAX_FRAMES && (
        <div className="pt-1 text-[11px] text-muted">
          showing {MAX_FRAMES} of {sorted.length} frames
        </div>
      )}
    </div>
  );
}

function Totals({ t }: { t: RunTrace }) {
  const { totals: x, grounding_audit: a } = t;
  const budget = x.budget_cap_microusd ? Math.min(x.cost_microusd / x.budget_cap_microusd, 1) : null;
  const cachedPct = x.input_tokens ? Math.round((x.cached_input_tokens / x.input_tokens) * 100) : 0;
  return (
    <div className="flex flex-wrap items-end gap-6">
      <Stat label="Latency" value={fmtMs(x.latency_ms)} />
      <Stat
        label="Cost"
        value={fmtUsd(x.cost_microusd)}
        sub={
          budget != null && (
            <span className="flex items-center gap-1">
              <span className="inline-block h-1 w-16 rounded bg-bg-3">
                <span
                  className={cx("block h-1 rounded", budget > 0.9 ? "bg-err" : "bg-accent")}
                  style={{ width: `${budget * 100}%` }}
                />
              </span>
              cap {fmtUsd(x.budget_cap_microusd)}
            </span>
          )
        }
      />
      <Stat
        label="Tokens in/out"
        value={`${x.input_tokens} / ${x.output_tokens}`}
        sub={`${cachedPct}% cached`}
      />
      <Stat label="Frames" value={t.frames.length} />
      <Stat label="Citations" value={t.citations.length} />
      <div className="flex gap-1">
        <Pill tone="ok">{a.verified_markers.length} verified</Pill>
        {a.unverified_markers.length > 0 && <Pill tone="err">{a.unverified_markers.length} unverified</Pill>}
        {a.quote_mismatches.length > 0 && <Pill tone="err">{a.quote_mismatches.length} quote mismatch</Pill>}
        {a.veto && (
          <Pill tone="err" className="animate-pulse">
            VETO
          </Pill>
        )}
      </div>
    </div>
  );
}

/** SSE: node_start/node_end → per-node live status; run_end → refetch everything. */
function useRunEvents(runId: string, active: boolean) {
  const qc = useQueryClient();
  const [live, setLive] = useState<Record<string, string>>({});
  useEffect(() => {
    if (!active) return;
    const es = new EventSource(runEventsUrl(runId));
    const onNode = (ev: MessageEvent<string>) => {
      const d = JSON.parse(ev.data) as RunEvent;
      setLive((p) => ({ ...p, [d.node_path]: ev.type === "node_start" ? "running" : d.status }));
      if (ev.type === "node_end") qc.invalidateQueries({ queryKey: ["trace", runId] });
    };
    es.addEventListener("node_start", onNode);
    es.addEventListener("node_end", onNode);
    es.addEventListener("run_end", () => {
      es.close();
      qc.invalidateQueries({ queryKey: ["run", runId] });
      qc.invalidateQueries({ queryKey: ["trace", runId] });
    });
    return () => es.close();
  }, [runId, active, qc]);
  return live;
}

export function RunPage() {
  const { runId = "" } = useParams();
  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.run(runId),
    refetchInterval: (q) => (q.state.data && TERMINAL.has(q.state.data.status) ? false : 3000),
  });
  const active = !!run.data && !TERMINAL.has(run.data.status);
  const trace = useQuery({
    queryKey: ["trace", runId, run.data?.status],
    queryFn: () => api.trace(runId),
    retry: false,
    placeholderData: (prev) => prev,
  });
  const live = useRunEvents(runId, active);
  const [alias, setAlias] = useState<string | null>(null);
  const [frame, setFrame] = useState<TraceFrame | null>(null);
  const [node, setNode] = useState<GraphNode | null>(null);
  const [repair, setRepair] = useState(false);
  const [blamed, setBlamed] = useState<string | null>(null);
  const onBlamed = useCallback((p: string | null) => setBlamed(p), []);

  const t = trace.data;
  const citations = t?.citations ?? [];
  const audit = t?.grounding_audit;
  const frames = (t?.frames ?? []).filter((f) => !node || f.node_path === node.path);
  const traceMissing = trace.error instanceof ApiError && trace.error.status === 404;

  return (
    <Query q={run}>
      {(r) => (
        <>
          <PageTitle
            actions={
              <Button onClick={() => setRepair(true)} disabled={active}>
                <Wrench size={12} /> Blame → Fix → Verify
              </Button>
            }
          >
            <span className="flex items-center gap-2">
              <span className="font-mono">{short(r.run_id, 14)}</span>
              <StatusPill status={r.status} />
              <Link to={`/workflows/${r.digest}`} className="text-xs font-normal text-accent hover:underline">
                {r.name} · {short(r.digest)}
              </Link>
            </span>
          </PageTitle>
          {r.error && <ErrorBox error={r.error} />}
          {t ? (
            <div className="mb-4">
              <Totals t={t} />
            </div>
          ) : trace.error && !(traceMissing && active) ? (
            <ErrorBox error={trace.error} />
          ) : null}
          <div className="grid gap-4 xl:grid-cols-[1fr_460px]">
            <div className="space-y-4">
              {t ? (
                <WorkflowGraph
                  graph={t.graph}
                  live={live}
                  blamed={blamed}
                  onSelect={(n) => setNode(node?.path === n.path ? null : n)}
                />
              ) : (
                <div className="rounded-md border border-dashed border-border p-6 text-xs text-muted">
                  {active ? "Running… the trace graph appears as frames land." : "No trace for this run."}
                </div>
              )}
              <Card
                title={node ? `Frames · ${node.path || "(root)"}` : "Frame timeline"}
                actions={
                  node && (
                    <Button variant="ghost" onClick={() => setNode(null)}>
                      all frames
                    </Button>
                  )
                }
              >
                <Timeline frames={frames} onPick={setFrame} />
              </Card>
            </div>
            <div className="space-y-4">
              <Card title="Output">
                {r.output == null ? (
                  <div className="text-xs text-muted">{active ? "Waiting for output…" : "No output."}</div>
                ) : (
                  <OutputView output={r.output} citations={citations} audit={audit} onOpen={setAlias} />
                )}
              </Card>
              {citations.length > 0 && (
                <Card title="Evidence">
                  <div className="space-y-1">
                    {citations.map((c) => {
                      const v = verdict(c.alias, citations, audit);
                      return (
                        <button
                          key={c.alias}
                          type="button"
                          onClick={() => setAlias(c.alias)}
                          className="flex w-full items-center gap-2 rounded px-1 py-0.5 text-left text-xs hover:bg-bg-2"
                        >
                          <Pill tone={v === "verified" ? "ok" : v === "conflict" ? "warn" : "err"}>
                            {c.alias}
                          </Pill>
                          <span className="truncate">{c.title || c.handle}</span>
                        </button>
                      );
                    })}
                  </div>
                </Card>
              )}
              {t && t.pinned_snapshots.length > 0 && (
                <Card title="Pinned snapshots">
                  {t.pinned_snapshots.map((p) => (
                    <div key={p.database_id} className="text-xs" title={p.source_snapshot_sha256}>
                      🔒 <b>{p.database_id}</b>{" "}
                      <span className="font-mono text-muted">
                        {short(p.publication_id, 12)} · rev {p.revision} ·{" "}
                        {short(p.source_snapshot_sha256, 12)}
                      </span>
                    </div>
                  ))}
                </Card>
              )}
            </div>
          </div>
          {alias && (
            <EvidenceDrawer
              alias={alias}
              citations={citations}
              audit={audit}
              onClose={() => setAlias(null)}
            />
          )}
          {frame && (
            <Drawer
              title={`${frame.node_path || "(root)"} · ${frame.node_class}`}
              onClose={() => setFrame(null)}
            >
              <div className="flex flex-wrap gap-1">
                <StatusPill status={frame.status} />
                <Pill>{frame.node_kind}</Pill>
                {frame.model && <Pill tone="algo">{frame.model}</Pill>}
                <Pill>{fmtMs(frame.latency_ms)}</Pill>
                <Pill>{fmtUsd(frame.cost_microusd)}</Pill>
                <Pill>
                  tok {frame.input_tokens} ({frame.cached_input_tokens} cached) → {frame.output_tokens}
                </Pill>
                {frame.fired_branches.map((b) => (
                  <Pill key={b} tone="accent">
                    fired {b}
                  </Pill>
                ))}
                {frame.unfired_branches.map((b) => (
                  <Pill key={b} className="opacity-50">
                    unfired {b}
                  </Pill>
                ))}
              </div>
              {frame.error && <ErrorBox error={frame.error} />}
              <Card title="Input">
                <JsonView value={frame.input_dump} />
              </Card>
              <Card title="Output">
                <JsonView value={frame.output_dump} />
              </Card>
              {frame.rendered_prompt && (
                <Card title="Prompt">
                  <JsonView value={frame.rendered_prompt} />
                </Card>
              )}
            </Drawer>
          )}
          {repair && <RepairDrawer runId={runId} onBlamed={onBlamed} onClose={() => setRepair(false)} />}
        </>
      )}
    </Query>
  );
}
