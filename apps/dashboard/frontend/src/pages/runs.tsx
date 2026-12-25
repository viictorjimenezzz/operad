import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2, ShieldAlert, ThumbsDown, ThumbsUp, Wrench } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ApiError,
  type Citation,
  type GraphNode,
  type Json,
  type RunDetail,
  type RunEvent,
  type RunSummary,
  type RunTrace,
  TERMINAL,
  type TraceFrame,
  api,
  blobUrl,
  runEventsUrl,
} from "../api";
import { DecisionPanel } from "../charts";
import { EvidenceDrawer, OutputView, verdict } from "../citations";
import { VerdictChip, WorkflowGraph } from "../graph";
import { RepairDrawer, field as input } from "../repair";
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
  leafName,
  short,
} from "../ui";

export function RunsPage() {
  const nav = useNavigate();
  const [filter, setFilter] = useState<"all" | "paused" | "running" | "error">("all");
  const q = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: 5000 });
  const allRows = q.data ?? [];
  const pausedCount = allRows.filter((r) => r.status === "paused").length;
  const runningCount = allRows.filter((r) => r.status === "running").length;
  const errorCount = allRows.filter((r) => r.status === "error" || r.status === "rejected").length;
  return (
    <>
      <PageTitle
        actions={
          <div className="flex flex-wrap items-center gap-1" data-testid="runs-filter">
            <Button variant={filter === "all" ? "primary" : "ghost"} onClick={() => setFilter("all")}>
              All ({allRows.length})
            </Button>
            <Button
              variant={filter === "paused" ? "primary" : "ghost"}
              onClick={() => setFilter("paused")}
              data-testid="filter-pending-approvals"
            >
              Pending Approvals
              {pausedCount > 0 && (
                <Pill tone="warn" data-testid="pending-approvals-badge">
                  {pausedCount}
                </Pill>
              )}
            </Button>
            <Button variant={filter === "running" ? "primary" : "ghost"} onClick={() => setFilter("running")}>
              Running ({runningCount})
            </Button>
            <Button variant={filter === "error" ? "primary" : "ghost"} onClick={() => setFilter("error")}>
              Errors ({errorCount})
            </Button>
          </div>
        }
      >
        Runs
      </PageTitle>
      <Query q={q}>
        {(rows) => {
          const shown = rows.filter((r) =>
            filter === "all"
              ? true
              : filter === "paused"
                ? r.status === "paused"
                : filter === "running"
                  ? r.status === "running"
                  : r.status === "error" || r.status === "rejected",
          );
          return (
            <DataTable
              rows={shown}
              onRowClick={(r) => nav(`/runs/${r.run_id}`)}
              empty={
                filter === "paused" ? "No runs awaiting approval." : "No runs yet. Start one from a workflow."
              }
              columns={[
                {
                  key: "run_id",
                  label: "Run",
                  render: (r) => <span className="font-mono">{short(r.run_id, 12)}</span>,
                },
                { key: "name", label: "Workflow", render: (r) => <b>{r.name}</b> },
                {
                  key: "status",
                  label: "Status",
                  render: (r) =>
                    r.status === "paused" ? <Paused r={r} /> : <StatusPill status={r.status} />,
                },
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
          );
        }}
      </Query>
    </>
  );
}

/** A paused run: its checkpoint prompt, payload + citations (collapsed) and Approve / Reject (resumes it in place,
 * then refreshes the list). */
function Paused({ r }: { r: RunSummary }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [open, setOpen] = useState(false);
  const cp = useQuery({
    queryKey: ["checkpoint", r.run_id],
    queryFn: () => api.checkpoint(r),
    enabled: open,
  });
  const decide = async (approved: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await api.resume(r, approved);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
      qc.invalidateQueries({ queryKey: ["runs"] });
    }
  };
  return (
    <div
      className="flex flex-wrap items-center gap-1.5"
      data-testid="paused-run"
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <StatusPill status="paused" />
      <span className="text-xs text-muted" data-testid="checkpoint-prompt">
        {r.checkpoint?.prompt}
      </span>
      <details
        className="w-full"
        data-testid="checkpoint-payload"
        onToggle={(e) => setOpen(e.currentTarget.open)}
      >
        <summary className="cursor-pointer text-[11px] text-muted">Payload · citations</summary>
        <JsonView value={r.checkpoint?.payload} className="max-h-48" />
        {(cp.data?.checkpoint?.citations ?? []).map((c) => (
          <div key={c.alias} className="text-[11px] text-muted">
            <b className="font-mono">[{c.alias}]</b> {c.title}
          </div>
        ))}
      </details>
      <Button variant="primary" disabled={busy} data-testid="approve" onClick={() => decide(true)}>
        Approve
      </Button>
      <Button disabled={busy} data-testid="reject" onClick={() => decide(false)}>
        Reject
      </Button>
      {error != null && <ErrorBox error={error} />}
    </div>
  );
}

const KIND_BAR: Record<string, string> = {
  cognitive: "bg-algo/70",
  platform: "bg-accent/70",
  transform: "bg-ok/60",
  composite: "bg-bg-3",
};
const MAX_FRAMES = 400;
/** An ok frame carrying an `error` note (a fallback, `degraded:` trimmed stragglers), or an `external_service:` / `degraded:` frame. */
const degraded = (f: TraceFrame) =>
  (f.status === "ok" && !!f.error) || /^(external_service|degraded):/.test(f.error ?? "");
const DegradedPill = ({ f }: { f: TraceFrame }) => (
  <Pill tone="warn" title={f.error ?? undefined} data-testid="frame-degraded">
    degraded
  </Pill>
);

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
          className="grid w-full grid-cols-[minmax(0,14rem)_1fr_14rem] items-center gap-2 rounded px-1 text-left text-[11px] hover:bg-bg-2"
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
            {degraded(f) && <DegradedPill f={f} />} {fmtMs(f.latency_ms)} · {fmtUsd(f.cost_microusd)}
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

/** The deepest Map/Loop whose `body` subtree holds `path`: its frames carry that container's item/iteration index. */
function ownerOf(path: string, containers: string[]) {
  let best: string | null = null;
  for (const c of containers) {
    const body = c === "" ? "body" : `${c}.body`;
    if ((path === body || path.startsWith(`${body}.`)) && (best == null || c.length > best.length)) best = c;
  }
  return best;
}

/** Map/Loop containers with their items/iterations (frames grouped by the index the body frames carry). */
function itemGroups(t: RunTrace) {
  const containers = t.graph.nodes.filter((n) => n.composite_kind === "map" || n.composite_kind === "loop");
  const paths = containers.map((n) => n.path);
  const owner = new Map(t.frames.map((f) => [f, ownerOf(f.node_path, paths)]));
  return containers
    .map((n) => {
      const by = new Map<number, TraceFrame[]>();
      for (const f of t.frames)
        if (f.iteration_or_item_index != null && owner.get(f) === n.path)
          by.set(f.iteration_or_item_index, [...(by.get(f.iteration_or_item_index) ?? []), f]);
      // auditor verdicts (`sufficient` / `ok`) of the leaves this loop's iterations own
      const verdicts = t.graph.nodes
        .filter((m) => m.trace_stats?.verdicts && ownerOf(m.path, paths) === n.path)
        .flatMap((m) => (m.trace_stats?.verdicts ?? []).map((v) => ({ ...v, name: leafName(m.class) })));
      return { node: n, items: [...by.entries()].sort((a, b) => a[0] - b[0]), verdicts, owner };
    })
    .filter((g) => g.items.length > 0);
}
type Item = { path: string; index: number };

function ItemSelector({
  groups,
  value,
  onChange,
}: { groups: ReturnType<typeof itemGroups>; value: Item | null; onChange: (v: Item | null) => void }) {
  return (
    <div className="space-y-2" data-testid="item-selector">
      {groups.map(({ node: n, items, verdicts }) => (
        <div key={n.path}>
          <div className="mb-1 flex items-center gap-1.5 text-[11px]">
            <Pill tone={n.composite_kind === "loop" ? "algo" : "neutral"}>
              {n.composite_kind === "loop" ? "iteration" : "item"}
            </Pill>
            <span className="font-mono">{n.path || "(root)"}</span>
            <span className="text-muted">
              {items.length}
              {n.loop && ` / ≤${n.loop.max_iter}`}
            </span>
            {n.trace_stats?.converged === false && <Pill tone="warn">max_iter hit</Pill>}
          </div>
          <div className="flex flex-wrap gap-1">
            {items.map(([i, fs]) => {
              const on = value?.path === n.path && value.index === i;
              const vs = verdicts.filter((v) => v.iteration === i);
              return (
                <button
                  key={i}
                  type="button"
                  onClick={() => onChange(on ? null : { path: n.path, index: i })}
                  title={`${fs.length} frames · ${fmtMs(Math.max(...fs.map((f) => f.latency_ms)))} · ${fmtUsd(
                    fs.reduce((a, f) => a + f.cost_microusd, 0),
                  )}`}
                  className={cx(
                    "min-w-7 rounded border px-1.5 font-mono text-[11px]",
                    on
                      ? "border-accent bg-accent-dim text-accent"
                      : "border-border-strong text-muted hover:text-text",
                    fs.some((f) => f.status === "error") && "border-err text-err",
                  )}
                >
                  {i}
                  {vs.length > 0 && (vs.every((v) => v.ok) ? " ✓" : " ✗")}
                </button>
              );
            })}
          </div>
          {verdicts.length > 0 && (
            <div className="mt-1.5 space-y-0.5" data-testid="hop-verdicts">
              {verdicts
                .filter((v) => value?.path !== n.path || v.iteration === value.index)
                .map((v, k) => (
                  <div key={k} className="flex items-baseline gap-1.5 text-[11px]">
                    <VerdictChip v={v} />
                    <span className="shrink-0 font-mono text-muted">{v.name}</span>
                    <span className="min-w-0 truncate" title={[v.missing_bridge, v.next_query].join("\n")}>
                      {v.missing_bridge && <span className="text-warn">missing {v.missing_bridge}</span>}
                      {v.missing_bridge && v.next_query && " · "}
                      {v.next_query && <span className="text-muted">→ {v.next_query}</span>}
                    </span>
                  </div>
                ))}
            </div>
          )}
        </div>
      ))}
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

/** Frame prompt: the exact prompt (static prefix + suffix) is fetched only once the viewer is expanded. */
function FullPrompt({ runId, index, suffix }: { runId: string; index: number; suffix: string }) {
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: ["prompt", runId, index],
    queryFn: () => api.framePrompt(runId, index),
    enabled: open && index >= 0,
  });
  const text = q.data?.full_prompt ?? suffix;
  return (
    <details
      className="rounded-md border border-border bg-bg-1"
      data-testid="full-prompt"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary className="cursor-pointer px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">
        {q.data ? `Full prompt · ${text.length} chars` : "Full prompt"}
      </summary>
      {q.error ? (
        <ErrorBox error={q.error} />
      ) : (
        <JsonView value={q.isFetching && !q.data ? "Loading…" : text} className="m-2 max-h-[60vh]" />
      )}
    </details>
  );
}

/** Prominent ApprovalGate Checkpoint Banner directly on `/runs/:runId` while `status === "paused"`. */
function CheckpointBanner({
  run,
  traceCitations,
  audit,
  onOpenCitation,
}: {
  run: RunDetail;
  traceCitations: Citation[];
  audit: RunTrace["grounding_audit"] | undefined;
  onOpenCitation: (alias: string) => void;
}) {
  const qc = useQueryClient();
  const [comment, setComment] = useState("");
  const [showOverride, setShowOverride] = useState(false);
  const [overrideText, setOverrideText] = useState("{\n  \n}");
  const [parseError, setParseError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const cpQuery = useQuery({
    queryKey: ["checkpoint", run.run_id, run.checkpoint?.checkpoint_id],
    queryFn: () => api.checkpoint(run),
    enabled: run.status === "paused",
  });

  if (run.status !== "paused" || !run.checkpoint) return null;
  const cp = run.checkpoint;
  const cpCitations = cpQuery.data?.checkpoint?.citations ?? [];
  const citations = traceCitations.length ? traceCitations : cpCitations;

  const decide = async (approved: boolean) => {
    setParseError(null);
    setError(null);
    let override: Record<string, Json> | undefined;
    if (showOverride && overrideText.trim() && overrideText.trim() !== "{}") {
      try {
        const parsed = JSON.parse(overrideText) as Json;
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          setParseError("Override must be a JSON object.");
          return;
        }
        override = parsed as Record<string, Json>;
      } catch (e) {
        setParseError(`Invalid override JSON: ${String(e)}`);
        return;
      }
    }
    setBusy(true);
    try {
      await api.resume(run, {
        approved,
        ...(comment.trim() ? { comment: comment.trim() } : {}),
        ...(override ? { override } : {}),
      });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["run", run.run_id] }),
        qc.invalidateQueries({ queryKey: ["trace", run.run_id] }),
        qc.invalidateQueries({ queryKey: ["checkpoint", run.run_id] }),
        qc.invalidateQueries({ queryKey: ["runs"] }),
      ]);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      className="mb-4 rounded-md border border-warn/60 bg-warn-dim/30 p-4"
      data-testid="checkpoint-banner"
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert size={15} className="text-warn" />
          <span className="text-xs font-semibold uppercase tracking-wider text-warn">
            Approval required · {cp.node_path || "gate"}
          </span>
          <Pill tone="warn">{short(cp.checkpoint_id, 12)}</Pill>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="primary" disabled={busy} onClick={() => decide(true)} data-testid="banner-approve">
            {busy && <Loader2 size={12} className="animate-spin" />} Approve
          </Button>
          <Button disabled={busy} onClick={() => decide(false)} data-testid="banner-reject">
            Reject
          </Button>
        </div>
      </div>

      {cp.prompt && <div className="mb-3 text-sm font-medium text-text">{cp.prompt}</div>}

      <div className="mb-3 rounded border border-border bg-bg-1 p-3">
        <div className="mb-1 text-[10px] uppercase tracking-wider text-muted-2">Checkpoint payload</div>
        <OutputView output={cp.payload} citations={citations} audit={audit} onOpen={onOpenCitation} />
        {citations.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1 border-t border-border pt-2">
            {citations.map((c) => (
              <button
                key={c.alias}
                type="button"
                onClick={() => onOpenCitation(c.alias)}
                className="inline-flex items-center gap-1 rounded border border-border-strong bg-bg-2 px-1.5 py-0.5 text-[11px] hover:border-accent"
              >
                <span className="font-mono text-accent">[{c.alias}]</span>
                <span className="max-w-48 truncate text-muted">{c.title || c.handle}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <input
            className={cx(input, "min-w-64 flex-1")}
            placeholder="Comment (optional, recorded with decision)"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            data-testid="checkpoint-comment"
          />
          <Button variant="ghost" onClick={() => setShowOverride((v) => !v)}>
            {showOverride ? "Hide override JSON" : "Override payload fields"}
          </Button>
        </div>
        {showOverride && (
          <textarea
            className={cx(input, "h-24 resize-y font-mono")}
            placeholder='{"field": "replacement value"}'
            value={overrideText}
            onChange={(e) => setOverrideText(e.target.value)}
            spellCheck={false}
            data-testid="checkpoint-override"
          />
        )}
        {parseError && <ErrorBox error={parseError} />}
        {error != null && <ErrorBox error={error} />}
      </div>
    </section>
  );
}

/** Compact human feedback bar (`0–1` / Pass-Fail + note) backed by `POST /api/runs/{run_id}/rating`. */
function RatingBar({ runId }: { runId: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["rating", runId], queryFn: () => api.getRating(runId) });
  const [score, setScore] = useState<string>("");
  const [note, setNote] = useState("");
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (!dirty && q.data) {
      setScore(q.data.score != null ? String(q.data.score) : "");
      setNote(q.data.note ?? "");
    }
  }, [q.data, dirty]);

  const save = useMutation({
    mutationFn: (payload: { score: number; note: string }) => api.rateRun(runId, payload),
    onSuccess: (saved) => {
      setDirty(false);
      setScore(saved.score != null ? String(saved.score) : "");
      setNote(saved.note ?? "");
      qc.setQueryData(["rating", runId], saved);
    },
  });

  const parsedScore = score.trim() === "" ? null : Number(score);
  const validScore =
    parsedScore != null && Number.isFinite(parsedScore) && parsedScore >= 0 && parsedScore <= 1;

  const quickRate = (val: number) => {
    setScore(String(val));
    setDirty(true);
    save.mutate({ score: val, note });
  };

  return (
    <div
      className="mb-4 flex flex-wrap items-center gap-2 rounded-md border border-border bg-bg-1 px-3 py-2 text-xs"
      data-testid="rating-bar"
    >
      <span className="text-[10px] font-semibold uppercase tracking-wider text-muted">Rate run</span>
      <Button
        variant={parsedScore === 1 ? "primary" : "default"}
        onClick={() => quickRate(1)}
        disabled={save.isPending}
        data-testid="rate-pass"
      >
        <ThumbsUp size={11} /> Pass (1.0)
      </Button>
      <Button
        variant={parsedScore === 0 ? "primary" : "default"}
        onClick={() => quickRate(0)}
        disabled={save.isPending}
        data-testid="rate-fail"
      >
        <ThumbsDown size={11} /> Fail (0.0)
      </Button>
      <input
        type="number"
        min={0}
        max={1}
        step={0.1}
        className={cx(input, "w-20 font-mono")}
        placeholder="0..1"
        value={score}
        onChange={(e) => {
          setScore(e.target.value);
          setDirty(true);
        }}
        aria-label="Rating score 0 to 1"
        data-testid="rate-score"
      />
      <input
        className={cx(input, "min-w-48 flex-1")}
        placeholder="Note / rationale (optional, saved to ratings.jsonl)"
        value={note}
        onChange={(e) => {
          setNote(e.target.value);
          setDirty(true);
        }}
        data-testid="rate-note"
      />
      <Button
        variant="primary"
        disabled={!validScore || save.isPending}
        onClick={() => validScore && parsedScore != null && save.mutate({ score: parsedScore, note })}
        data-testid="rate-save"
      >
        {save.isPending ? <Loader2 size={11} className="animate-spin" /> : <Check size={11} />} Save
      </Button>
      {q.data?.score != null && !dirty && (
        <Pill tone={q.data.score >= 0.8 ? "ok" : q.data.score >= 0.5 ? "warn" : "err"}>
          Rated {q.data.score.toFixed(2)}
        </Pill>
      )}
      {save.error && <span className="text-err">{String(save.error)}</span>}
    </div>
  );
}

const SHA_REF = /^sha256:([0-9a-f]{64})$/;

/** Recursively extract `sha256:<64hex>` image `blob_ref` hashes from frame input/output dumps. */
function extractBlobRefs(value: Json): string[] {
  const found = new Set<string>();
  const walk = (v: Json) => {
    if (typeof v === "string") {
      const m = SHA_REF.exec(v);
      if (m?.[1]) found.add(m[1]);
    } else if (Array.isArray(v)) {
      for (const item of v) walk(item);
    } else if (v && typeof v === "object") {
      for (const child of Object.values(v)) walk(child);
    }
  };
  walk(value);
  return [...found];
}

function BlobThumbnails({ refs }: { refs: string[] }) {
  const [hidden, setHidden] = useState<Record<string, boolean>>({});
  const visible = refs.filter((h) => !hidden[h]);
  if (!visible.length) return null;
  return (
    <Card title={`Images (${visible.length})`}>
      <div className="flex flex-wrap gap-2" data-testid="blob-thumbnails">
        {visible.map((sha) => (
          <a
            key={sha}
            href={blobUrl(sha)}
            target="_blank"
            rel="noreferrer"
            className="group overflow-hidden rounded border border-border bg-bg p-1 hover:border-accent"
            title={`sha256:${sha}`}
          >
            <img
              src={blobUrl(sha)}
              alt={`Blob ${short(sha, 12)}`}
              className="h-24 w-24 rounded object-cover"
              onError={() => setHidden((p) => ({ ...p, [sha]: true }))}
            />
            <div className="mt-0.5 text-center font-mono text-[10px] text-muted">{short(sha, 10)}</div>
          </a>
        ))}
      </div>
    </Card>
  );
}

/** SSE: node_start/node_end → per-node live status; run_paused/run_resumed/run_end → refetch live without refresh. */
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
    const refresh = () => {
      qc.invalidateQueries({ queryKey: ["run", runId] });
      qc.invalidateQueries({ queryKey: ["trace", runId] });
      qc.invalidateQueries({ queryKey: ["checkpoint", runId] });
      qc.invalidateQueries({ queryKey: ["runs"] });
    };
    es.addEventListener("node_start", onNode);
    es.addEventListener("node_end", onNode);
    es.addEventListener("run_paused", () => {
      es.close();
      refresh();
    });
    es.addEventListener("run_resumed", refresh);
    es.addEventListener("run_end", () => {
      es.close();
      refresh();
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
  const active = !!run.data && !TERMINAL.has(run.data.status) && run.data.status !== "paused";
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
  const [blamed, setBlamed] = useState<string[]>([]);
  const onBlamed = useCallback((p: string[]) => setBlamed(p), []);
  const [item, setItem] = useState<Item | null>(null);

  const t = trace.data;
  const citations = t?.citations ?? [];
  const audit = t?.grounding_audit;
  const groups = useMemo(() => (t ? itemGroups(t) : []), [t]);
  const owner = useMemo(() => groups.find((g) => g.node.path === item?.path)?.owner, [groups, item]);
  const inItem = (f: TraceFrame) =>
    !item ||
    f.node_path === item.path ||
    (owner?.get(f) === item.path && f.iteration_or_item_index === item.index);
  const frames = (t?.frames ?? []).filter((f) => (!node || f.node_path === node.path) && inItem(f));
  const focus = useMemo(
    () =>
      item && t && owner
        ? new Set(
            t.frames
              .filter((f) => owner.get(f) === item.path && f.iteration_or_item_index === item.index)
              .map((f) => f.node_path),
          )
        : null,
    [item, t, owner],
  );
  const decisions = (t?.graph.nodes ?? []).filter((n) => n.trace_stats?.decision);
  const nDegraded = t?.frames.filter(degraded).length ?? 0;
  const pickNode = (n: GraphNode) => {
    const group = groups.find((g) => g.node.path === n.path);
    if (group)
      return setItem(item?.path === n.path ? null : { path: n.path, index: group.items[0]?.[0] ?? 0 });
    setNode(node?.path === n.path ? null : n);
  };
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
              {nDegraded > 0 && (
                <Pill tone="warn" title="ok frames carrying an error note" data-testid="run-degraded">
                  {nDegraded} degraded
                </Pill>
              )}
              <Link to={`/workflows/${r.digest}`} className="text-xs font-normal text-accent hover:underline">
                {r.name} · {short(r.digest)}
              </Link>
            </span>
          </PageTitle>
          {r.error && <ErrorBox error={r.error} />}
          <CheckpointBanner run={r} traceCitations={citations} audit={audit} onOpenCitation={setAlias} />
          <RatingBar runId={r.run_id} />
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
                  focus={focus}
                  onSelect={pickNode}
                />
              ) : (
                <div className="rounded-md border border-dashed border-border p-6 text-xs text-muted">
                  {active ? "Running… the trace graph appears as frames land." : "No trace for this run."}
                </div>
              )}
              <Card
                title={[
                  node ? `Frames · ${node.path || "(root)"}` : "Frame timeline",
                  item && `${item.path || "(root)"} #${item.index}`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                actions={
                  (node || item) && (
                    <Button
                      variant="ghost"
                      onClick={() => {
                        setNode(null);
                        setItem(null);
                      }}
                    >
                      all frames
                    </Button>
                  )
                }
              >
                <Timeline frames={frames} onPick={setFrame} />
              </Card>
            </div>
            <div className="space-y-4">
              {groups.length > 0 && (
                <Card title="Map / Loop items">
                  <ItemSelector groups={groups} value={item} onChange={setItem} />
                </Card>
              )}
              {decisions.length > 0 && (
                <Card title="Decisions">
                  <div className="space-y-3">
                    {decisions.map((n) => (
                      <div key={n.path} className={cx(node?.path === n.path && "rounded ring-1 ring-accent")}>
                        <div className="mb-1 font-mono text-[11px] text-accent">{n.path || n.name}</div>
                        {n.trace_stats?.decision && <DecisionPanel d={n.trace_stats.decision} />}
                      </div>
                    ))}
                  </div>
                </Card>
              )}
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
                {degraded(frame) && <DegradedPill f={frame} />}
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
              {frame.error &&
                (degraded(frame) ? (
                  <div className="font-mono text-xs text-warn">{frame.error}</div>
                ) : (
                  <ErrorBox error={frame.error} />
                ))}
              <BlobThumbnails
                refs={[
                  ...new Set([...extractBlobRefs(frame.input_dump), ...extractBlobRefs(frame.output_dump)]),
                ]}
              />
              {frame.tool_calls && frame.tool_calls.length > 0 && (
                <Card title={`Tool calls (${frame.tool_calls.length})`}>
                  <div className="space-y-2" data-testid="frame-tool-calls">
                    {frame.tool_calls.map((tc, idx) => (
                      <div key={tc.id ?? idx} className="rounded border border-border bg-bg p-2 text-xs">
                        <div className="mb-1 flex items-center gap-2">
                          <Pill tone="accent">{tc.name ?? "tool"}</Pill>
                          {tc.id && <span className="font-mono text-[10px] text-muted">{tc.id}</span>}
                          {tc.error && <Pill tone="err">error</Pill>}
                        </div>
                        {tc.arguments !== undefined && (
                          <div className="mt-1">
                            <div className="text-[10px] uppercase tracking-wider text-muted-2">Arguments</div>
                            <JsonView value={tc.arguments} className="max-h-40" />
                          </div>
                        )}
                        {(tc.result !== undefined || tc.output !== undefined) && (
                          <div className="mt-1">
                            <div className="text-[10px] uppercase tracking-wider text-muted-2">Result</div>
                            <JsonView value={tc.result ?? tc.output} className="max-h-40" />
                          </div>
                        )}
                        {tc.error && <ErrorBox error={tc.error} />}
                      </div>
                    ))}
                  </div>
                </Card>
              )}
              <Card title="Input">
                <JsonView value={frame.input_dump} />
              </Card>
              <Card title="Output">
                <JsonView value={frame.output_dump} />
              </Card>
              {frame.rendered_prompt != null && (
                <FullPrompt
                  runId={runId}
                  index={t?.frames.indexOf(frame) ?? -1}
                  suffix={frame.rendered_prompt}
                />
              )}
            </Drawer>
          )}
          {repair && (
            <RepairDrawer
              runId={runId}
              workflowName={r.name}
              onBlamed={onBlamed}
              onClose={() => setRepair(false)}
            />
          )}
        </>
      )}
    </Query>
  );
}
