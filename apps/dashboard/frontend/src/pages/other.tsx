import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { useState } from "react";
import { useParams } from "react-router-dom";
import {
  type BenchArm,
  type BenchFit,
  type BenchSuite,
  type Bootstrap,
  type CassetteEntry,
  type Gate,
  type Json,
  TERMINAL,
  api,
  pick,
} from "../api";
import { ParetoScatter, type Point, withFrontier } from "../charts";
import { JobEvents, JobFactsView, JobProgress, useJob } from "../repair";
import {
  AutoTable,
  Card,
  type Column,
  DataTable,
  Empty,
  ErrorBox,
  PageTitle,
  Pill,
  Query,
  StatusPill,
  cell,
  cx,
  fmtMs,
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

export function FitPage() {
  const { jobId = "" } = useParams();
  const { q, events } = useJob(jobId);
  return (
    <Query q={q}>
      {(job) => {
        const rows = rowsOf(job.result, "candidates", "pareto_front", "pareto", "frontier");
        const points = toPoints(rows);
        return (
          <>
            <PageTitle>
              <span className="flex items-center gap-2">
                Fit <span className="font-mono text-xs text-muted">{short(jobId, 14)}</span>{" "}
                <StatusPill status={job.status} />
              </span>
            </PageTitle>
            <div className="space-y-4">
              {job.error && <ErrorBox error={job.error} />}
              <Card title="Progress">
                <div className="space-y-3">
                  <JobProgress events={events} cap={num(pick(job.result, "cap_microusd"))} />
                  {job.result != null && <JobFactsView result={job.result} diffKey="diffs" />}
                </div>
              </Card>
              <Card title="Cost vs quality · Pareto frontier">
                {points.length ? (
                  <ParetoScatter points={points} />
                ) : (
                  <Empty>
                    {TERMINAL.has(job.status) ? "No scored candidates." : "Fitting… candidates appear here."}
                  </Empty>
                )}
              </Card>
              {rows.length > 0 && (
                <Card title="Candidates">
                  <AutoTable rows={rows} />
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
  const list = useQuery({ queryKey: ["cassettes"], queryFn: api.cassettes });
  const [name, setName] = useState<string | null>(null);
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
  return (
    <>
      <PageTitle>Cassettes</PageTitle>
      <div className="grid gap-4 xl:grid-cols-[360px_1fr]">
        <Query q={list}>
          {() => (
            <div className="space-y-px">
              {rows.length === 0 && <Empty>No cassettes recorded.</Empty>}
              {rows.map((r) => (
                <button
                  key={nameOf(r)}
                  type="button"
                  onClick={() => setName(nameOf(r))}
                  className={cx(
                    "flex w-full justify-between rounded px-2 py-1 text-left text-xs hover:bg-bg-2",
                    name === nameOf(r) && "bg-bg-2 text-accent",
                  )}
                >
                  <span className="truncate font-mono">{nameOf(r)}</span>
                  <span className="text-muted">{String(r.entries ?? r.count ?? "")}</span>
                </button>
              ))}
            </div>
          )}
        </Query>
        {name ? (
          <Query q={entries}>
            {(d) => (
              <DataTable<CassetteEntry>
                rows={Array.isArray(d) ? d : d.entries}
                empty="Empty cassette."
                columns={[
                  { key: "kind", label: "Kind" },
                  {
                    key: "key",
                    label: "Key",
                    render: (e) => <span className="font-mono text-muted">{short(e.key, 16)}</span>,
                  },
                  {
                    key: "response_preview",
                    label: "Response",
                    render: (e) => (
                      <span className="line-clamp-3 whitespace-pre-wrap">{e.response_preview}</span>
                    ),
                  },
                ]}
              />
            )}
          </Query>
        ) : (
          <Empty>Select a cassette to inspect its entries.</Empty>
        )}
      </div>
    </>
  );
}
