import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { type CassetteEntry, type Json, api, pick } from "../api";
import { jobQuery } from "../repair";
import {
  AutoTable,
  Card,
  DataTable,
  Empty,
  JsonView,
  PageTitle,
  Query,
  StatusPill,
  cx,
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

interface Point {
  id: string;
  cost: number;
  quality: number;
  lo: number | null;
  hi: number | null;
  frontier: boolean;
}

function toPoints(rows: Record<string, unknown>[]): Point[] {
  const pts = rows
    .map((r, i) => {
      const o = r as { [k: string]: Json };
      const ci = pick(o, "ci", "quality_ci");
      return {
        id: String(pick(o, "spec_digest", "name", "id") ?? i),
        cost: num(pick(o, "cost_microusd", "cost")) ?? Number.NaN,
        quality: num(pick(o, "quality", "score", "mean")) ?? Number.NaN,
        lo: num(pick(o, "ci_low")) ?? (Array.isArray(ci) ? num(ci[0]) : null),
        hi: num(pick(o, "ci_high")) ?? (Array.isArray(ci) ? num(ci[1]) : null),
        frontier: false,
      };
    })
    .filter((p) => Number.isFinite(p.cost) && Number.isFinite(p.quality));
  for (const p of pts)
    p.frontier = !pts.some(
      (q) =>
        q !== p && q.cost <= p.cost && q.quality >= p.quality && (q.cost < p.cost || q.quality > p.quality),
    );
  return pts;
}

const ticks = (lo: number, hi: number, n = 4) =>
  Array.from({ length: n + 1 }, (_, i) => lo + ((hi - lo) * i) / n);

/** Cost (x) vs quality (y) with the non-dominated frontier as a step line. Plain SVG. */
function ParetoScatter({ points }: { points: Point[] }) {
  const [hover, setHover] = useState<Point | null>(null);
  const W = 640;
  const H = 360;
  const m = { l: 48, r: 16, t: 12, b: 36 };
  const xs = points.map((p) => p.cost);
  const ys = points.flatMap((p) => [p.quality, p.lo ?? p.quality, p.hi ?? p.quality]);
  const [x0, x1] = [0, Math.max(...xs) * 1.08 || 1];
  const [y0, y1] = [Math.min(...ys, 0), Math.max(...ys, 1)];
  const sx = (v: number) => m.l + ((v - x0) / (x1 - x0)) * (W - m.l - m.r);
  const sy = (v: number) => H - m.b - ((v - y0) / (y1 - y0 || 1)) * (H - m.t - m.b);
  const front = points.filter((p) => p.frontier).sort((a, b) => a.cost - b.cost);
  const step = front
    .map((p, i) => `${i ? "H" : "M"}${sx(p.cost)} ${i ? `V${sy(p.quality)}` : sy(p.quality)}`)
    .join(" ");
  return (
    <div className="relative">
      <div className="mb-2 flex gap-4 text-[11px] text-muted">
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-accent" /> Pareto frontier
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-muted-2" /> dominated
        </span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full max-w-3xl"
        role="img"
        aria-label="Cost versus quality scatter"
      >
        {ticks(y0, y1).map((t) => (
          <g key={`y${t}`}>
            <line x1={m.l} x2={W - m.r} y1={sy(t)} y2={sy(t)} stroke="var(--color-border)" />
            <text x={m.l - 6} y={sy(t) + 3} textAnchor="end" fontSize="10" fill="var(--color-muted)">
              {t.toFixed(2)}
            </text>
          </g>
        ))}
        {ticks(x0, x1).map((t) => (
          <text
            key={`x${t}`}
            x={sx(t)}
            y={H - m.b + 14}
            textAnchor="middle"
            fontSize="10"
            fill="var(--color-muted)"
          >
            {fmtUsd(Math.round(t))}
          </text>
        ))}
        <text x={(W + m.l) / 2} y={H - 4} textAnchor="middle" fontSize="10" fill="var(--color-muted)">
          cost per run
        </text>
        <text
          x={12}
          y={H / 2}
          textAnchor="middle"
          fontSize="10"
          fill="var(--color-muted)"
          transform={`rotate(-90 12 ${H / 2})`}
        >
          quality
        </text>
        <path d={step} fill="none" stroke="var(--color-accent)" strokeWidth={2} opacity={0.6} />
        {points.map((p) => (
          <g key={p.id} onMouseEnter={() => setHover(p)} onMouseLeave={() => setHover(null)}>
            {p.lo != null && p.hi != null && (
              <line
                x1={sx(p.cost)}
                x2={sx(p.cost)}
                y1={sy(p.lo)}
                y2={sy(p.hi)}
                stroke="var(--color-muted-2)"
                strokeWidth={1.5}
              />
            )}
            <circle cx={sx(p.cost)} cy={sy(p.quality)} r={12} fill="transparent" />
            <circle
              cx={sx(p.cost)}
              cy={sy(p.quality)}
              r={hover === p ? 6 : 4.5}
              fill={p.frontier ? "var(--color-accent)" : "var(--color-muted-2)"}
              stroke="var(--color-bg-1)"
              strokeWidth={2}
            />
          </g>
        ))}
      </svg>
      {hover && (
        <div
          className="pointer-events-none absolute rounded border border-border-strong bg-bg-2 px-2 py-1 font-mono text-[11px] shadow-lg"
          style={{
            left: `${(sx(hover.cost) / W) * 100}%`,
            top: `calc(${(sy(hover.quality) / H) * 100}% + 8px)`,
          }}
        >
          <div>{short(hover.id, 16)}</div>
          <div className="text-muted">
            {fmtUsd(hover.cost)} · q={hover.quality.toFixed(3)}
            {hover.lo != null && hover.hi != null && ` [${hover.lo.toFixed(3)}, ${hover.hi.toFixed(3)}]`}
          </div>
        </div>
      )}
    </div>
  );
}

export function FitPage() {
  const { jobId = "" } = useParams();
  const q = useQuery(jobQuery(jobId));
  return (
    <Query q={q}>
      {(job) => {
        const rows = rowsOf(job.result, "candidates", "pareto", "frontier");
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
              <Card title="Cost vs quality">
                {points.length ? <ParetoScatter points={points} /> : <Empty>No scored candidates yet.</Empty>}
              </Card>
              {rows.length > 0 && (
                <Card title="Candidates">
                  <AutoTable rows={rows} />
                </Card>
              )}
              <Card title={`Events (${job.events.length})`}>
                <JsonView value={job.events} />
              </Card>
            </div>
          </>
        );
      }}
    </Query>
  );
}

export function BenchmarksPage() {
  const q = useQuery({ queryKey: ["benchmarks"], queryFn: api.benchmarks });
  return (
    <>
      <PageTitle>Benchmarks</PageTitle>
      <Query q={q}>
        {(data) => <AutoTable rows={rowsOf(data, "scorecards", "items")} empty="No scorecards found." />}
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
