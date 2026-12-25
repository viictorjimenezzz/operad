import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Play, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  type BenchArm,
  type BenchFit,
  type BenchSuite,
  type Bootstrap,
  type CassetteEntry,
  type Gate,
  type Job,
  type Json,
  TERMINAL,
  api,
  pick,
} from "../api";
import { ParetoScatter, type Point, withFrontier } from "../charts";
import {
  JobEvents,
  JobFactsView,
  JobProgress,
  PromoteButton,
  SideBySideDiff,
  field as input,
  useJob,
} from "../repair";
import {
  AutoTable,
  Button,
  Card,
  type Column,
  DataTable,
  Empty,
  ErrorBox,
  JsonView,
  PageTitle,
  Pill,
  Query,
  StatusPill,
  cell,
  cx,
  fmtMs,
  fmtTime,
  fmtUsd,
  short,
} from "../ui";

const rowsOf = (v: Json | undefined, ...keys: string[]): Record<string, unknown>[] => {
  const arr = Array.isArray(v) ? v : pick(v, ...keys);
  return Array.isArray(arr)
    ? arr.filter((r): r is { [k: string]: Json } => !!r && typeof r === "object" && !Array.isArray(r))
    : [];
};
const num = (v: Json | undefined) => (typeof v === "number" ? v : null);

/** `job.result.candidates: [{digest?, cost_microusd, quality, p95_ms, ci?}]` → scatter points. */
const toPoints = (rows: Record<string, unknown>[]): Point[] =>
  withFrontier(
    rows.map((r, i) => {
      const o = r as { [k: string]: Json };
      const ci = pick(o, "ci", "quality_ci");
      return {
        id: String(pick(o, "digest", "spec_digest", "name", "id") ?? `#${i}`),
        cost: num(pick(o, "cost_microusd", "cost")) ?? Number.NaN,
        quality: num(pick(o, "quality", "score", "mean")) ?? Number.NaN,
        p95: num(pick(o, "p95_ms", "latency_p95_ms")),
        lo: num(pick(o, "ci_low")) ?? (Array.isArray(ci) ? num(ci[0]) : null),
        hi: num(pick(o, "ci_high")) ?? (Array.isArray(ci) ? num(ci[1]) : null),
      };
    }),
  );

/** Persisted Jobs & Optimization Console (`/fit`). */
export function OptimizeConsolePage() {
  const nav = useNavigate();
  const [kindFilter, setKindFilter] = useState<"all" | "fit" | "repair">("all");
  const q = useQuery({
    queryKey: ["jobs"],
    queryFn: () => api.jobs(),
    refetchInterval: 5000,
  });

  const deltaOf = (j: Job) => {
    const d = pick(j.result, "delta");
    const before = num(pick(d, "before"));
    const after = num(pick(d, "after"));
    if (before == null || after == null) return null;
    return { before, after, diff: after - before };
  };

  return (
    <>
      <PageTitle
        actions={
          <div className="flex items-center gap-1">
            {(["all", "fit", "repair"] as const).map((k) => (
              <Button
                key={k}
                variant={kindFilter === k ? "primary" : "ghost"}
                onClick={() => setKindFilter(k)}
              >
                {k}
              </Button>
            ))}
          </div>
        }
      >
        Optimize &amp; Repair Jobs
      </PageTitle>
      <Query q={q}>
        {(jobs) => {
          const rows = jobs.filter((j) => kindFilter === "all" || j.kind === kindFilter);
          return (
            <div className="space-y-4">
              <DataTable<Job>
                rows={rows}
                onRowClick={(j) =>
                  nav(j.kind === "fit" ? `/fit/${j.job_id}` : `/runs/${j.meta?.run_id ?? ""}`)
                }
                empty="No optimization or repair jobs yet. Open a workflow to start a Fit, or inspect a run for Blame → Fix → Verify."
                columns={[
                  {
                    key: "job_id",
                    label: "Job",
                    render: (j) => (
                      <Link
                        to={`/fit/${j.job_id}`}
                        onClick={(e) => e.stopPropagation()}
                        className="font-mono text-accent hover:underline"
                      >
                        {short(j.job_id, 12)}
                      </Link>
                    ),
                  },
                  {
                    key: "kind",
                    label: "Kind / Mode",
                    render: (j) => (
                      <span className="flex items-center gap-1">
                        <Pill tone={j.kind === "fit" ? "algo" : "accent"}>{j.kind}</Pill>
                        {j.meta?.mode && <Pill>{j.meta.mode}</Pill>}
                      </span>
                    ),
                  },
                  {
                    key: "workflow",
                    label: "Workflow",
                    render: (j) =>
                      j.meta?.digest ? (
                        <Link
                          to={`/workflows/${j.meta.digest}`}
                          onClick={(e) => e.stopPropagation()}
                          className="text-accent hover:underline"
                        >
                          <b>{j.meta.workflow_name ?? short(j.meta.digest, 12)}</b>
                        </Link>
                      ) : (
                        <span className="text-muted">–</span>
                      ),
                  },
                  { key: "status", label: "Status", render: (j) => <StatusPill status={j.status} /> },
                  {
                    key: "delta",
                    label: "Delta",
                    render: (j) => {
                      const d = deltaOf(j);
                      if (!d) return <span className="text-muted-2">–</span>;
                      return (
                        <span className={cx("font-mono", d.diff >= 0 ? "text-ok" : "text-err")}>
                          {d.before.toFixed(3)} → {d.after.toFixed(3)} ({d.diff >= 0 ? "+" : ""}
                          {d.diff.toFixed(3)})
                        </span>
                      );
                    },
                  },
                  {
                    key: "spend",
                    label: "Spend",
                    render: (j) => fmtUsd(num(pick(j.result, "cost_spent_microusd", "spent_microusd"))),
                  },
                  {
                    key: "created_at",
                    label: "Started",
                    render: (j) => fmtTime(j.created_at),
                  },
                  {
                    key: "actions",
                    label: "Actions",
                    render: (j) => {
                      const outDigest = pick(j.result, "digest");
                      return (
                        <span className="flex items-center gap-2">
                          <Link
                            to={`/fit/${j.job_id}`}
                            onClick={(e) => e.stopPropagation()}
                            className="text-xs text-accent hover:underline"
                          >
                            Inspect
                          </Link>
                          {j.status === "ok" && typeof outDigest === "string" && (
                            <PromoteButton
                              digest={outDigest}
                              workflowName={j.meta?.workflow_name}
                              onClickStop
                            />
                          )}
                        </span>
                      );
                    },
                  },
                ]}
              />
            </div>
          );
        }}
      </Query>
    </>
  );
}

export function FitPage() {
  const { jobId = "" } = useParams();
  const { q, events } = useJob(jobId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  return (
    <Query q={q}>
      {(job) => {
        const rows = rowsOf(job.result, "candidates", "pareto_front", "pareto", "frontier");
        const points = toPoints(rows);
        const bestDigest = pick(job.result, "digest");
        const activeId =
          selectedId ?? (typeof bestDigest === "string" ? bestDigest : (points[0]?.id ?? null));
        const selectedRow =
          rows.find((r, i) => {
            const o = r as { [k: string]: Json };
            const id = String(pick(o, "digest", "spec_digest", "name", "id") ?? `#${i}`);
            return id === activeId;
          }) ?? null;
        const selObj = selectedRow as { [k: string]: Json } | null;
        const selDigest = selObj ? pick(selObj, "digest", "spec_digest") : null;
        const selDiffs = selObj ? rowsOf(pick(selObj, "diffs")) : [];
        const fallbackDiffs =
          selDiffs.length === 0 && typeof selDigest === "string" && selDigest === bestDigest
            ? rowsOf(pick(job.result, "diffs"))
            : selDiffs;
        const workflowName = job.meta?.workflow_name;

        return (
          <>
            <PageTitle
              actions={
                <div className="flex items-center gap-2">
                  <Link to="/fit" className="text-xs text-muted hover:text-text">
                    ← All jobs
                  </Link>
                  {typeof bestDigest === "string" && (
                    <PromoteButton digest={bestDigest} workflowName={workflowName} />
                  )}
                </div>
              }
            >
              <span className="flex items-center gap-2">
                {job.kind === "repair" ? "Repair" : "Fit"}{" "}
                <span className="font-mono text-xs text-muted">{short(jobId, 14)}</span>{" "}
                <StatusPill status={job.status} />
                {job.meta?.mode && <Pill tone="algo">{job.meta.mode}</Pill>}
                {workflowName && job.meta?.digest && (
                  <Link
                    to={`/workflows/${job.meta.digest}`}
                    className="text-xs font-normal text-accent hover:underline"
                  >
                    {workflowName}
                  </Link>
                )}
              </span>
            </PageTitle>
            <div className="space-y-4">
              {job.error && <ErrorBox error={job.error} />}
              <Card title="Progress">
                <div className="space-y-3">
                  <JobProgress events={events} cap={num(pick(job.result, "cap_microusd"))} />
                  {job.result != null && (
                    <JobFactsView result={job.result} diffKey={job.kind === "repair" ? "diff" : "diffs"} />
                  )}
                </div>
              </Card>
              <Card title="Cost vs quality · Pareto frontier">
                {points.length ? (
                  <ParetoScatter
                    points={points}
                    selectedId={activeId}
                    onSelect={(p) => setSelectedId(p.id)}
                  />
                ) : (
                  <Empty>
                    {TERMINAL.has(job.status) ? "No scored candidates." : "Fitting… candidates appear here."}
                  </Empty>
                )}
              </Card>

              {selObj && (
                <Card
                  title={
                    <span className="flex items-center gap-2">
                      Candidate diff{" "}
                      <span className="font-mono text-accent">
                        {typeof selDigest === "string" ? short(selDigest, 14) : activeId}
                      </span>
                      {pick(selObj, "is_best") === true && <Pill tone="ok">best</Pill>}
                    </span>
                  }
                  actions={
                    typeof selDigest === "string" ? (
                      <div className="flex items-center gap-2">
                        <Link
                          to={`/workflows/${selDigest}`}
                          className="font-mono text-[11px] text-accent hover:underline"
                        >
                          Open workflow
                        </Link>
                        <PromoteButton digest={selDigest} workflowName={workflowName} />
                      </div>
                    ) : null
                  }
                >
                  <div className="space-y-3" data-testid="candidate-inspector">
                    <div className="flex flex-wrap gap-2 text-xs">
                      <Pill tone="accent">quality {f3(num(pick(selObj, "quality")))}</Pill>
                      <Pill>{fmtUsd(num(pick(selObj, "cost_microusd")))}</Pill>
                      <Pill>p95 {fmtMs(num(pick(selObj, "p95_ms")))}</Pill>
                    </div>
                    {fallbackDiffs.length > 0 ? (
                      <div className="space-y-3">
                        {fallbackDiffs.map((d, idx) => (
                          <SideBySideDiff
                            key={idx}
                            path={String(d.path ?? "")}
                            old={(d.old as Json) ?? null}
                            next={(d.new as Json) ?? null}
                          />
                        ))}
                      </div>
                    ) : (
                      <div className="text-xs text-muted">
                        Seed baseline (no parameter changes from the starting workflow).
                      </div>
                    )}
                  </div>
                </Card>
              )}

              {rows.length > 0 && (
                <Card title="Candidates (click a row to inspect)">
                  <DataTable
                    rows={rows}
                    onRowClick={(r) => {
                      const idx = rows.indexOf(r);
                      const o = r as { [k: string]: Json };
                      setSelectedId(String(pick(o, "digest", "spec_digest", "name", "id") ?? `#${idx}`));
                    }}
                    columns={[
                      {
                        key: "digest",
                        label: "Digest",
                        render: (r) => {
                          const d = (r as { [k: string]: Json }).digest;
                          return (
                            <span className="flex items-center gap-1.5 font-mono">
                              {typeof d === "string" ? short(d, 12) : "–"}
                              {(r as { [k: string]: Json }).is_best === true && <Pill tone="ok">best</Pill>}
                            </span>
                          );
                        },
                      },
                      {
                        key: "quality",
                        label: "Quality",
                        render: (r) => (
                          <span className="font-mono">{f3(num((r as { [k: string]: Json }).quality))}</span>
                        ),
                      },
                      {
                        key: "cost_microusd",
                        label: "Cost",
                        render: (r) => fmtUsd(num((r as { [k: string]: Json }).cost_microusd)),
                      },
                      {
                        key: "p95_ms",
                        label: "p95",
                        render: (r) => fmtMs(num((r as { [k: string]: Json }).p95_ms)),
                      },
                      {
                        key: "diffs",
                        label: "Changes",
                        render: (r) => {
                          const ds = rowsOf((r as { [k: string]: Json }).diffs);
                          return ds.length ? (
                            <span className="font-mono text-[11px] text-accent">
                              {ds.map((d) => String(d.path ?? "")).join(", ")}
                            </span>
                          ) : (
                            <span className="text-muted-2">seed</span>
                          );
                        },
                      },
                      {
                        key: "promote",
                        label: "",
                        render: (r) => {
                          const d = (r as { [k: string]: Json }).digest;
                          return typeof d === "string" ? (
                            <PromoteButton digest={d} workflowName={workflowName} onClickStop />
                          ) : null;
                        },
                      },
                    ]}
                  />
                </Card>
              )}
              <Card title={`Events (${events.length})`}>
                <JobEvents events={events} />
              </Card>
            </div>
          </>
        );
      }}
    </Query>
  );
}

const BASE = "baseline_a";
const delta = (v: number | null | undefined, base: number | null | undefined) =>
  v == null || base == null ? null : (
    <span
      className={cx(
        "ml-1 text-[10px]",
        v - base > 0 ? "text-ok" : v - base < 0 ? "text-err" : "text-muted-2",
      )}
    >
      {v - base >= 0 ? "+" : ""}
      {(v - base).toFixed(3)}
    </span>
  );
const f3 = (v: number | null | undefined) => (v == null ? "–" : v.toFixed(3));

const boot = (b: Bootstrap | null) =>
  b
    ? `Δ ${b.mean_delta >= 0 ? "+" : ""}${b.mean_delta.toFixed(3)} [${b.ci_low.toFixed(3)}, ${b.ci_high.toFixed(3)}] ${b.verdict}`
    : "–";

/** One optimizer run (`fit_quality` / `pareto_fit`): paired-bootstrap verdicts vs its references, leaks, live spend. */
function FitLine({ f }: { f: BenchFit }) {
  return (
    <div className="flex flex-wrap items-center gap-1 text-[11px]" data-testid="bench-fit" title={f.source}>
      <Pill tone="algo">fit · {f.mode}</Pill>
      <span className="text-muted">{f.steps ?? "?"} steps</span>
      {f.blocked && (
        <>
          <Pill tone="warn" data-testid="fit-blocked">
            blocked
          </Pill>
          <span className="text-muted">{f.blocked}</span>
        </>
      )}
      {f.chosen !== undefined && <Pill tone={f.chosen ? "accent" : "warn"}>chosen {f.chosen ?? "none"}</Pill>}
      {f.diffs && <span className="text-muted">{f.diffs.length} param diff(s)</span>}
      {f.abstained && (
        <>
          <Pill tone="warn" data-testid="fit-abstained">
            abstained
          </Pill>
          <span className="text-muted">{f.abstain_reason}</span>
        </>
      )}
      {Object.entries(f.vs).map(([k, b]) => (
        <span key={k} className="font-mono">
          vs {k}: {boot(b)}
        </span>
      ))}
      {f.leaks != null && <Pill tone={f.leaks ? "err" : "ok"}>{f.leaks} leak(s)</Pill>}
      {!f.blocked && <span className="text-muted">live {fmtUsd(f.live_spend_microusd)}</span>}
    </div>
  );
}

function SuiteCard({ s }: { s: BenchSuite }) {
  const base = s.arms.find((a) => a.arm === BASE);
  const metric = s.primary_metric ?? "primary";
  const gm = s.gate_metric && s.gate_metric !== s.primary_metric ? s.gate_metric : null;
  const gate = (a: BenchArm) => (gm ? (a.secondary[gm] ?? null) : a.primary_mean);
  const best = Math.max(...s.arms.map((a) => (a.errors ? null : gate(a)) ?? Number.NEGATIVE_INFINITY)); // errored arms: partial means
  const chosen = new Set(s.fits.map((f) => f.chosen));
  const strata = [...new Set(s.arms.flatMap((a) => Object.keys(a.by_stratum)))].sort();
  const points = withFrontier(
    s.arms.map((a) => ({
      id: a.arm,
      cost: a.mean_cost_microusd ?? Number.NaN,
      quality: gate(a) ?? Number.NaN,
      p95: a.p95_latency_ms,
      lo: null,
      hi: null,
    })),
  );
  const score = (v: (a: BenchArm) => number | null, isGate: boolean) => (a: BenchArm) => (
    <span className={cx("font-mono", isGate && v(a) === best && "font-bold text-accent")}>
      {f3(v(a))}
      {a !== base && base && delta(v(a), v(base))}
    </span>
  );
  const cols: Column<BenchArm>[] = [
    {
      key: "arm",
      label: "Arm",
      render: (a) => (
        <span className="flex items-center gap-1">
          <b title={a.source}>{a.arm}</b>
          {chosen.has(a.arm) && <Pill tone="accent">chosen</Pill>}
        </span>
      ),
    },
    {
      key: "n",
      label: "n",
      render: (a) => (
        <span className="whitespace-nowrap">
          {a.n}
          {!!a.errors && <span className="ml-1 text-[10px] text-err">{a.errors} err</span>}
        </span>
      ),
    },
    ...(gm ? [{ key: "gate", label: `${gm} (gate)`, render: score(gate, true) }] : []),
    { key: "primary_mean", label: metric, render: score((a) => a.primary_mean, !gm) },
    ...strata.map((k) => ({
      key: `s:${k}`,
      label: k,
      render: (a: BenchArm) => (
        <span className="whitespace-nowrap font-mono" title={a.metric ? `${a.metric} by stratum` : undefined}>
          {f3(a.by_stratum[k])}
          {a !== base && a.metric === base?.metric && delta(a.by_stratum[k], base?.by_stratum[k])}
        </span>
      ),
    })),
    { key: "citation_grounding_rate", label: "Grounding", render: (a) => cell(a.citation_grounding_rate) },
    {
      key: "mean_cost_microusd",
      label: "Cost",
      render: (a) => (
        <span className="whitespace-nowrap font-mono" title={fmtUsd(a.mean_cost_microusd)}>
          {a.mean_cost_microusd?.toFixed(0) ?? "–"} <span className="text-[10px] text-muted">µUSD</span>
        </span>
      ),
    },
    { key: "p50_latency_ms", label: "p50", render: (a) => fmtMs(a.p50_latency_ms) },
    { key: "p95_latency_ms", label: "p95", render: (a) => fmtMs(a.p95_latency_ms) },
  ];
  return (
    <Card
      title={
        <>
          {s.suite} · {s.split} · <span className="normal-case">{metric}</span>
        </>
      }
    >
      <div className="space-y-3" data-testid="suite">
        <DataTable rows={s.arms} columns={cols} />
        {s.fits.map((f) => (
          <FitLine key={f.source} f={f} />
        ))}
        {points.length > 0 && <ParetoScatter points={points} yLabel={gm ?? metric} />}
      </div>
    </Card>
  );
}

const GATE_TONE = { pass: "ok", fail: "err", pending: "neutral" } as const;
const checkStatus = (ok: boolean | null) => (ok === true ? "pass" : ok === false ? "fail" : "pending");

/** One gate: a header button toggles its criteria table (status, measured value, threshold, evidence files). */
function GateCard({ g }: { g: Gate }) {
  const [open, setOpen] = useState(false);
  const passed = g.checks.filter((c) => c.ok === true).length;
  return (
    <div data-testid={`gate-card-${g.gate}`} data-status={g.status} className="text-xs">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={`gate-criteria-${g.gate}`}
        onClick={() => setOpen(!open)}
        className="flex w-full items-baseline gap-2 rounded text-left hover:bg-bg-2"
      >
        <ChevronRight
          className={cx("size-3 shrink-0 self-center text-muted transition-transform", open && "rotate-90")}
        />
        <b className="shrink-0">Gate {g.gate}</b>
        <Pill tone={GATE_TONE[g.status]}>{g.status}</Pill>
        <span className="text-[11px] text-muted">{g.target}</span>
        <span className="ml-auto shrink-0 font-mono text-[10px] text-muted-2">
          {passed}/{g.checks.length} pass
        </span>
      </button>
      {open && (
        <div className="mt-1 ml-5 overflow-auto rounded border border-border">
          <table
            id={`gate-criteria-${g.gate}`}
            data-testid={`gate-criteria-${g.gate}`}
            className="w-full text-[11px]"
          >
            <thead className="bg-bg-2 text-left text-[10px] uppercase tracking-wider text-muted">
              <tr>
                {["Criterion", "Status", "Measured", "Threshold", "Evidence"].map((h) => (
                  <th key={h} className="whitespace-nowrap px-2 py-1 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {g.checks.map((c) => (
                <tr key={c.label} data-testid="gate-criterion" className="border-t border-border align-top">
                  <td className="px-2 py-1 text-muted">{c.label}</td>
                  <td className="px-2 py-1">
                    <Pill tone={GATE_TONE[checkStatus(c.ok)]}>{checkStatus(c.ok)}</Pill>
                  </td>
                  <td className="px-2 py-1 font-mono">{String(c.value)}</td>
                  <td className="px-2 py-1 font-mono text-muted">{c.threshold ?? "–"}</td>
                  <td className="px-2 py-1 font-mono text-[10px] text-muted">
                    {c.evidence.length ? c.evidence.map((f) => <div key={f}>{f}</div>) : "–"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** 00-VISION §3 Gates 1–5, each derived server-side from the result files present (pending without evidence). */
function GatesPanel({ gates }: { gates: Gate[] }) {
  return (
    <Card title="Vision gates">
      <div className="space-y-2" data-testid="gates">
        {gates.map((g) => (
          <GateCard key={g.gate} g={g} />
        ))}
      </div>
    </Card>
  );
}

export function BenchmarksPage() {
  const q = useQuery({ queryKey: ["benchmarks"], queryFn: api.benchmarks });
  return (
    <>
      <PageTitle>Benchmarks</PageTitle>
      <Query q={q}>
        {(data) => (
          <div className="space-y-4">
            {data.gates.length > 0 && <GatesPanel gates={data.gates} />}
            {data.suites.length === 0 && <Empty>No scorecards found under $OPERAD_BENCHMARKS_DIR.</Empty>}
            {data.suites.map((s) => (
              <SuiteCard key={`${s.suite}/${s.split}`} s={s} />
            ))}
            {!!data.errors?.length && (
              <Card title="Skipped files">
                <AutoTable rows={data.errors as unknown as Record<string, unknown>[]} />
              </Card>
            )}
          </div>
        )}
      </Query>
    </>
  );
}

export function CassettesPage() {
  const nav = useNavigate();
  const list = useQuery({ queryKey: ["cassettes"], queryFn: api.cassettes });
  const workflows = useQuery({ queryKey: ["workflows"], queryFn: api.workflows });
  const [name, setName] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [modelFilter, setModelFilter] = useState("");
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [replayDigest, setReplayDigest] = useState("");
  const entries = useQuery({
    queryKey: ["cassette", name],
    queryFn: () => api.cassette(name ?? ""),
    enabled: !!name,
  });
  const nameOf = (r: Record<string, unknown>) => String(r.name ?? r.path ?? "");
  const rows = (list.data ? rowsOf(list.data, "cassettes", "items") : []).concat(
    Array.isArray(list.data)
      ? list.data.filter((x): x is string => typeof x === "string").map((n) => ({ name: n }))
      : [],
  );

  const rawEntries: CassetteEntry[] = useMemo(() => {
    if (!entries.data) return [];
    return Array.isArray(entries.data) ? entries.data : entries.data.entries;
  }, [entries.data]);

  const kinds = useMemo(
    () => [...new Set(rawEntries.map((e) => e.kind).filter((x): x is string => Boolean(x)))].sort(),
    [rawEntries],
  );
  const models = useMemo(
    () => [...new Set(rawEntries.map((e) => e.model).filter((x): x is string => Boolean(x)))].sort(),
    [rawEntries],
  );
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return rawEntries.filter((e) => {
      if (kindFilter && e.kind !== kindFilter) return false;
      if (modelFilter && e.model !== modelFilter) return false;
      if (!q) return true;
      return (
        e.key.toLowerCase().includes(q) ||
        (e.kind ?? "").toLowerCase().includes(q) ||
        (e.model ?? "").toLowerCase().includes(q) ||
        e.response_preview.toLowerCase().includes(q) ||
        JSON.stringify(e.request ?? "")
          .toLowerCase()
          .includes(q)
      );
    });
  }, [rawEntries, kindFilter, modelFilter, search]);

  const wfList = workflows.data ?? [];
  const targetDigest = replayDigest || wfList[0]?.digest || "";

  return (
    <>
      <PageTitle>Cassettes</PageTitle>
      <div className="grid gap-4 xl:grid-cols-[300px_1fr]">
        <Query q={list}>
          {() => (
            <div className="space-y-px">
              {rows.length === 0 && <Empty>No cassettes recorded.</Empty>}
              {rows.map((r) => (
                <button
                  key={nameOf(r)}
                  type="button"
                  onClick={() => {
                    setName(nameOf(r));
                    setExpanded({});
                  }}
                  className={cx(
                    "flex w-full justify-between rounded px-2 py-1 text-left text-xs hover:bg-bg-2",
                    name === nameOf(r) && "bg-bg-2 text-accent",
                  )}
                >
                  <span className="truncate font-mono">{nameOf(r)}</span>
                  <span className="text-muted">
                    {typeof r.size_bytes === "number"
                      ? `${Math.max(1, Math.round(r.size_bytes / 1024))} KB`
                      : String(r.entries ?? r.count ?? "")}
                  </span>
                </button>
              ))}
            </div>
          )}
        </Query>
        {name ? (
          <div className="space-y-3">
            <Card
              title={<span className="font-mono normal-case">{name}</span>}
              actions={
                <div className="flex items-center gap-2">
                  {wfList.length > 0 && (
                    <select
                      className={cx(input, "w-44")}
                      value={targetDigest}
                      onChange={(e) => setReplayDigest(e.target.value)}
                      aria-label="Workflow to replay with"
                    >
                      {wfList.map((w) => (
                        <option key={w.digest} value={w.digest}>
                          {w.name} ({short(w.digest, 8)})
                        </option>
                      ))}
                    </select>
                  )}
                  <Button
                    variant="primary"
                    disabled={!targetDigest}
                    onClick={() =>
                      nav(
                        `/workflows/${encodeURIComponent(targetDigest)}?cassette=${encodeURIComponent(name)}`,
                      )
                    }
                    data-testid="replay-with-cassette"
                  >
                    <Play size={12} /> Replay run with cassette
                  </Button>
                </div>
              }
            >
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <div className="relative min-w-48 flex-1">
                  <Search size={12} className="pointer-events-none absolute top-2 left-2 text-muted" />
                  <input
                    className={cx(input, "pl-7")}
                    placeholder="Filter by key, kind, model, request/response…"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </div>
                <select
                  className={cx(input, "w-32")}
                  value={kindFilter}
                  onChange={(e) => setKindFilter(e.target.value)}
                  aria-label="Filter by kind"
                >
                  <option value="">All kinds</option>
                  {kinds.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
                <select
                  className={cx(input, "w-40")}
                  value={modelFilter}
                  onChange={(e) => setModelFilter(e.target.value)}
                  aria-label="Filter by model"
                >
                  <option value="">All models</option>
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
                <span className="text-[11px] text-muted">
                  {filtered.length} / {rawEntries.length} entries
                </span>
              </div>
              <Query q={entries}>
                {() =>
                  filtered.length === 0 ? (
                    <Empty>No matching cassette entries.</Empty>
                  ) : (
                    <div className="space-y-1.5" data-testid="cassette-entries">
                      {filtered.map((e, i) => {
                        const open = !!expanded[i];
                        return (
                          <div key={`${e.key}-${i}`} className="rounded border border-border bg-bg">
                            <button
                              type="button"
                              onClick={() => setExpanded((p) => ({ ...p, [i]: !p[i] }))}
                              className="flex w-full flex-wrap items-center gap-2 px-2.5 py-1.5 text-left text-xs hover:bg-bg-2"
                            >
                              <ChevronRight
                                size={12}
                                className={cx(
                                  "shrink-0 text-muted transition-transform",
                                  open && "rotate-90",
                                )}
                              />
                              <Pill tone={e.kind === "llm" ? "algo" : "accent"}>{e.kind ?? "effect"}</Pill>
                              {e.model && <Pill tone="neutral">{e.model}</Pill>}
                              <span className="font-mono text-[11px] text-muted">{short(e.key, 18)}</span>
                              <span className="min-w-0 flex-1 truncate text-[11px] text-muted-2">
                                {e.response_preview.slice(0, 120)}
                              </span>
                              <span className="shrink-0 font-mono text-[11px] text-muted">
                                {fmtMs(e.latency_ms)} · {fmtUsd(e.cost_microusd)}
                              </span>
                            </button>
                            {open && (
                              <div className="space-y-2 border-t border-border p-2.5">
                                <div className="font-mono text-[10px] text-muted">full key: {e.key}</div>
                                {e.request !== undefined && e.request !== null && (
                                  <div>
                                    <div className="mb-1 text-[10px] uppercase tracking-wider text-muted-2">
                                      Request
                                    </div>
                                    <JsonView value={e.request} className="max-h-72" />
                                  </div>
                                )}
                                <div>
                                  <div className="mb-1 text-[10px] uppercase tracking-wider text-muted-2">
                                    Response
                                  </div>
                                  <JsonView value={e.response ?? e.response_preview} className="max-h-72" />
                                </div>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )
                }
              </Query>
            </Card>
          </div>
        ) : (
          <Empty>Select a cassette to inspect its entries.</Empty>
        )}
      </div>
    </>
  );
}
