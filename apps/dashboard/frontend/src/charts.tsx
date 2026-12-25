import { useState } from "react";
import type { DecisionStats, LabelP } from "./api";
import { Pill, cx, fmtMs, fmtUsd, short } from "./ui";

// -- decision bars ---------------------------------------------------------------------------
const SEG = [
  "var(--color-accent)",
  "var(--color-algo)",
  "var(--color-warn)",
  "var(--color-ok)",
  "var(--color-err)",
];
const segColor = (i: number) => SEG[i % SEG.length];
/** Entropy normalised by its maximum ln(k) for k labels: 0 = certain, 1 = uniform. */
const normEntropy = (h: number, k: number) => (k > 1 ? Math.min(h / Math.log(k), 1) : 0);
const pct = (p: number) => `${Math.round(p * 100)}%`;

/** One stacked bar of label probabilities (graph nodes). */
export function StackBar({ labels, name }: { labels: LabelP[]; name?: string }) {
  return (
    <div
      className="flex items-center gap-1.5 text-[10px] text-muted"
      title={labels.map((l) => `${l.label}: ${pct(l.mean_p)}`).join("\n")}
    >
      {name && <span className="w-14 truncate font-mono">{name}</span>}
      <div className="flex h-1.5 flex-1 overflow-hidden rounded bg-bg-3" data-testid="decision-bar">
        {labels.map((l, i) => (
          <div key={l.label} style={{ width: pct(l.mean_p), background: segColor(i) }} />
        ))}
      </div>
      <span className="w-16 truncate text-right font-mono">
        {labels[0]?.label} {labels[0] && pct(labels[0].mean_p)}
      </span>
    </div>
  );
}

const sortedLabels = (ls: LabelP[]) => [...ls].sort((a, b) => b.mean_p - a.mean_p);

/** Compact decision summary drawn inside a graph node: one stacked bar per axis + entropy + escalations. */
export function DecisionMini({ d }: { d: DecisionStats }) {
  const rows = d.axes?.length
    ? d.axes.slice(0, 3)
    : [{ axis: "", labels: d.labels, escalations: d.escalations }];
  const k = d.labels.length; // top-level stats = the first (relevance) axis
  return (
    <div className="space-y-0.5">
      {rows.map((r) => (
        <StackBar key={r.axis} name={r.axis} labels={sortedLabels(r.labels)} />
      ))}
      <EntropyRow h={d.mean_entropy} k={k} escalations={d.escalations} n={d.n} />
    </div>
  );
}
export const decisionRows = (d: DecisionStats | null | undefined) =>
  d ? Math.min(d.axes?.length || 1, 3) + 1 : 0;

function EntropyRow({ h, k, escalations, n }: { h: number; k: number; escalations: number; n: number }) {
  const e = normEntropy(h, k);
  return (
    <div
      className="flex items-center gap-1.5 text-[10px] text-muted"
      title={`mean entropy ${h.toFixed(3)} nats`}
    >
      <span className="w-14 font-mono">H</span>
      <div className="relative h-1.5 flex-1 rounded bg-bg-3" data-testid="entropy-bar">
        <div
          className={cx("absolute inset-y-0 left-0 rounded", e > 0.7 ? "bg-warn" : "bg-muted")}
          style={{ width: pct(e) }}
        />
      </div>
      <span className={cx("w-16 text-right font-mono", escalations > 0 && "text-warn")}>
        ↑{escalations}/{n}
      </span>
    </div>
  );
}

function LabelBars({ labels }: { labels: LabelP[] }) {
  return (
    <div className="space-y-0.5">
      {sortedLabels(labels).map((l, i) => (
        <div key={l.label} className="grid grid-cols-[7rem_1fr_3rem] items-center gap-2 text-[11px]">
          <span className="truncate font-mono">{l.label}</span>
          <div className="h-2 rounded bg-bg-3" data-testid="decision-bar">
            <div className="h-2 rounded" style={{ width: pct(l.mean_p), background: segColor(i) }} />
          </div>
          <span className="text-right font-mono text-muted">{pct(l.mean_p)}</span>
        </div>
      ))}
    </div>
  );
}

/** Full decision panel (Run inspector): per-label probability bars, per axis for the batch scorer. */
export function DecisionPanel({ d }: { d: DecisionStats }) {
  const k = d.labels.length; // top-level stats = the first (relevance) axis
  return (
    <div className="space-y-2" data-testid="decision-panel">
      <div className="flex flex-wrap gap-1">
        <Pill>n={d.n}</Pill>
        <Pill tone="accent">conf {d.mean_confidence.toFixed(2)}</Pill>
        <Pill tone={d.escalations ? "warn" : "neutral"}>escalations {d.escalations}</Pill>
      </div>
      {d.axes?.length ? (
        d.axes.map((a) => (
          <div key={a.axis}>
            <div className="mb-0.5 flex justify-between font-mono text-[10px] uppercase tracking-wider text-muted-2">
              {a.axis} {a.escalations > 0 && <span className="text-warn">↑{a.escalations}</span>}
            </div>
            <LabelBars labels={a.labels} />
          </div>
        ))
      ) : (
        <LabelBars labels={d.labels} />
      )}
      <EntropyRow h={d.mean_entropy} k={k} escalations={d.escalations} n={d.n} />
    </div>
  );
}

// -- Pareto scatter --------------------------------------------------------------------------
export interface Point {
  id: string;
  cost: number;
  quality: number;
  p95: number | null;
  lo: number | null;
  hi: number | null;
  frontier: boolean;
}

/** Marks the non-dominated points (lower cost, higher quality). */
export function withFrontier(pts: Omit<Point, "frontier">[]): Point[] {
  const ok = pts.filter((p) => Number.isFinite(p.cost) && Number.isFinite(p.quality));
  return ok.map((p) => ({
    ...p,
    frontier: !ok.some(
      (q) =>
        q !== p && q.cost <= p.cost && q.quality >= p.quality && (q.cost < p.cost || q.quality > p.quality),
    ),
  }));
}

const ticks = (lo: number, hi: number, n = 4) =>
  Array.from({ length: n + 1 }, (_, i) => lo + ((hi - lo) * i) / n);

/** Cost (x) vs quality (y); frontier joined by a step line; marker radius ∝ p95 latency. Plain SVG. */
export function ParetoScatter({
  points,
  yLabel = "quality",
  selectedId = null,
  onSelect,
}: {
  points: Point[];
  yLabel?: string;
  selectedId?: string | null;
  onSelect?: (p: Point) => void;
}) {
  const [hover, setHover] = useState<Point | null>(null);
  const W = 640;
  const H = 360;
  const m = { l: 48, r: 16, t: 12, b: 36 };
  const xs = points.map((p) => p.cost);
  const ys = points.flatMap((p) => [p.quality, p.lo ?? p.quality, p.hi ?? p.quality]);
  const [x0, x1] = [0, Math.max(...xs) * 1.08 || 1];
  const [lo, hi] = [Math.min(...ys), Math.max(...ys)];
  const pad = Math.max((hi - lo) * 0.15, 0.02); // zoom to the scores (a 0–1 axis squeezes close arms together)
  const [y0, y1] = [Math.max(Math.min(lo, 0), lo - pad), hi <= 1 ? Math.min(1, hi + pad) : hi + pad];
  const sx = (v: number) => m.l + ((v - x0) / (x1 - x0)) * (W - m.l - m.r);
  const sy = (v: number) => H - m.b - ((v - y0) / (y1 - y0 || 1)) * (H - m.t - m.b);
  const p95max = Math.max(...points.map((p) => p.p95 ?? 0), 1);
  const r = (p: Point) => (p.p95 == null ? 5 : 3.5 + 10 * (p.p95 / p95max));
  const front = points.filter((p) => p.frontier).sort((a, b) => a.cost - b.cost);
  const step = front
    .map((p, i) => `${i ? "H" : "M"}${sx(p.cost)} ${i ? `V${sy(p.quality)}` : sy(p.quality)}`)
    .join(" ");
  return (
    <div data-testid="pareto">
      <div className="mb-2 flex flex-wrap gap-4 text-[11px] text-muted">
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-accent" /> Pareto frontier
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-muted-2" /> dominated
        </span>
        <span>marker size ∝ p95 latency</span>
        {onSelect && <span className="text-accent">click any dot to inspect diff &amp; promote</span>}
      </div>
      <div className="relative max-w-3xl">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Pareto frontier">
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
              {Math.round(t).toLocaleString()}
            </text>
          ))}
          <text x={(W + m.l) / 2} y={H - 4} textAnchor="middle" fontSize="10" fill="var(--color-muted)">
            mean cost per run (µUSD)
          </text>
          <text
            x={12}
            y={H / 2}
            textAnchor="middle"
            fontSize="10"
            fill="var(--color-muted)"
            transform={`rotate(-90 12 ${H / 2})`}
          >
            {yLabel}
          </text>
          <path d={step} fill="none" stroke="var(--color-accent)" strokeWidth={2} opacity={0.6} />
          {points.map((p) => {
            const selected = selectedId === p.id;
            return (
              <g
                key={p.id}
                data-point={p.id}
                role={onSelect ? "button" : undefined}
                tabIndex={onSelect ? 0 : undefined}
                className={onSelect ? "cursor-pointer" : undefined}
                onMouseEnter={() => setHover(p)}
                onMouseLeave={() => setHover(null)}
                onClick={() => onSelect?.(p)}
                onKeyDown={(e) => {
                  if (onSelect && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    onSelect(p);
                  }
                }}
              >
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
                <circle cx={sx(p.cost)} cy={sy(p.quality)} r={Math.max(r(p), 12)} fill="transparent" />
                {selected && (
                  <circle
                    cx={sx(p.cost)}
                    cy={sy(p.quality)}
                    r={r(p) + 5}
                    fill="none"
                    stroke="var(--color-accent)"
                    strokeWidth={2}
                  />
                )}
                <circle
                  cx={sx(p.cost)}
                  cy={sy(p.quality)}
                  r={hover === p || selected ? r(p) + 1.5 : r(p)}
                  fill={p.frontier ? "var(--color-accent)" : "var(--color-muted-2)"}
                  fillOpacity={selected ? 1 : 0.8}
                  stroke="var(--color-bg-1)"
                  strokeWidth={2}
                />
                <text
                  x={sx(p.cost) > W * 0.7 ? sx(p.cost) - r(p) - 4 : sx(p.cost) + r(p) + 4}
                  textAnchor={sx(p.cost) > W * 0.7 ? "end" : "start"}
                  y={sy(p.quality) + 3}
                  fontSize="10"
                  fill={selected ? "var(--color-accent)" : "var(--color-muted)"}
                >
                  {short(p.id, 24)}
                </text>
              </g>
            );
          })}
        </svg>
        {hover && (
          <div
            className="pointer-events-none absolute rounded border border-border-strong bg-bg-2 px-2 py-1 font-mono text-[11px] shadow-lg"
            style={{
              left: `${(sx(hover.cost) / W) * 100}%`,
              top: `calc(${(sy(hover.quality) / H) * 100}% + 8px)`,
            }}
          >
            <div>{hover.id}</div>
            <div className="text-muted">
              {Math.round(hover.cost).toLocaleString()} µUSD ({fmtUsd(hover.cost)}) · {yLabel}=
              {hover.quality.toFixed(3)}
              {hover.lo != null && hover.hi != null && ` [${hover.lo.toFixed(3)}, ${hover.hi.toFixed(3)}]`}
              {hover.p95 != null && ` · p95 ${fmtMs(hover.p95)}`}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
