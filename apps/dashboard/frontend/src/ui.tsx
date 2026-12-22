import { X } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { ApiError } from "./api";

export const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");

export const fmtUsd = (micro: number | null | undefined) =>
  micro == null ? "–" : micro === 0 ? "$0" : `$${(micro / 1e6).toFixed(micro < 10_000 ? 5 : 3)}`;
export const fmtMs = (ms: number | null | undefined) =>
  ms == null ? "–" : ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(2)}s`;
export const fmtTime = (t: string | number | null | undefined) => {
  if (t == null || t === "") return "–";
  const d = new Date(typeof t === "number" && t < 1e12 ? t * 1000 : t);
  return Number.isNaN(d.getTime()) ? String(t) : d.toLocaleString();
};
export const short = (s: string | null | undefined, n = 10) => (s ? (s.length > n ? s.slice(0, n) : s) : "–");
export const leafName = (cls: string) => cls.split(/[.:]/).pop() ?? cls;

export type Tone = "neutral" | "accent" | "ok" | "warn" | "err" | "algo";
const TONES: Record<Tone, string> = {
  neutral: "border-border-strong bg-bg-2 text-muted",
  accent: "border-accent/40 bg-accent-dim text-accent",
  ok: "border-ok/40 bg-ok-dim text-ok",
  warn: "border-warn/40 bg-warn-dim text-warn",
  err: "border-err/40 bg-err-dim text-err",
  algo: "border-algo/40 bg-algo-dim text-algo",
};

export function Pill({
  tone = "neutral",
  title,
  className,
  children,
}: { tone?: Tone; title?: string | undefined; className?: string | undefined; children: ReactNode }) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center gap-1 whitespace-nowrap rounded border px-1.5 py-px font-mono text-[10px] leading-4",
        TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export const statusTone = (s: string | null | undefined): Tone =>
  s === "ok" || s === "done" || s === "finished" || s === "succeeded"
    ? "ok"
    : s === "error" || s === "failed"
      ? "err"
      : s === "running" || s === "queued" || s === "pending"
        ? "accent"
        : "neutral";

export const StatusPill = ({ status }: { status: string | null | undefined }) => (
  <Pill tone={statusTone(status)} className={status === "running" ? "animate-pulse" : undefined}>
    {status ?? "–"}
  </Pill>
);

export function Button({
  variant = "default",
  className,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "ghost" }) {
  return (
    <button
      type="button"
      {...rest}
      className={cx(
        "inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        variant === "primary" && "border-accent/60 bg-accent-dim text-accent hover:bg-accent/20",
        variant === "default" && "border-border-strong bg-bg-2 text-text hover:bg-bg-3",
        variant === "ghost" && "border-transparent text-muted hover:bg-bg-2 hover:text-text",
        className,
      )}
    />
  );
}

export function Card({
  title,
  actions,
  className,
  children,
}: { title?: ReactNode; actions?: ReactNode; className?: string; children: ReactNode }) {
  return (
    <section className={cx("rounded-md border border-border bg-bg-1", className)}>
      {title != null && (
        <header className="flex items-center justify-between gap-2 border-b border-border px-3 py-1.5">
          <h2 className="text-[11px] font-semibold uppercase tracking-wider text-muted">{title}</h2>
          {actions}
        </header>
      )}
      <div className="p-3">{children}</div>
    </section>
  );
}

export function JsonView({ value, className }: { value: unknown; className?: string }) {
  return (
    <pre
      className={cx(
        "max-h-96 overflow-auto rounded border border-border bg-bg p-2 font-mono text-[11px] leading-snug text-muted",
        className,
      )}
    >
      {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="min-w-24">
      <div className="text-[10px] uppercase tracking-wider text-muted-2">{label}</div>
      <div className="font-mono text-sm">{value}</div>
      {sub != null && <div className="text-[10px] text-muted">{sub}</div>}
    </div>
  );
}

export interface Column<T> {
  key: string;
  label: string;
  render?: (row: T) => ReactNode;
  className?: string;
}

export function DataTable<T>({
  rows,
  columns,
  onRowClick,
  empty = "Nothing here yet.",
}: { rows: T[]; columns: Column<T>[]; onRowClick?: (row: T) => void; empty?: string }) {
  if (!rows.length) return <Empty>{empty}</Empty>;
  return (
    <div className="overflow-auto rounded-md border border-border">
      <table className="w-full border-collapse text-xs">
        <thead className="bg-bg-2 text-left text-[10px] uppercase tracking-wider text-muted">
          <tr>
            {columns.map((c) => (
              <th key={c.key} className="whitespace-nowrap px-3 py-1.5 font-medium">
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr
              key={i}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              onKeyDown={onRowClick ? (e) => e.key === "Enter" && onRowClick(row) : undefined}
              tabIndex={onRowClick ? 0 : undefined}
              className={cx("border-t border-border", onRowClick && "cursor-pointer hover:bg-bg-2")}
            >
              {columns.map((c) => (
                <td key={c.key} className={cx("px-3 py-1.5 align-top", c.className)}>
                  {c.render ? c.render(row) : cell((row as Record<string, unknown>)[c.key])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export const cell = (v: unknown): ReactNode =>
  v == null ? (
    <span className="text-muted-2">–</span>
  ) : typeof v === "object" ? (
    <span className="font-mono text-[11px] text-muted">{JSON.stringify(v).slice(0, 80)}</span>
  ) : typeof v === "number" ? (
    <span className="font-mono">{Number.isInteger(v) ? v : v.toFixed(3)}</span>
  ) : (
    String(v)
  );

/** Generic table for arrays of flat-ish records with unknown keys (scorecards, cassette lists). */
export function AutoTable({
  rows,
  onRowClick,
  empty,
}: { rows: Record<string, unknown>[]; onRowClick?: (row: Record<string, unknown>) => void; empty?: string }) {
  const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))].slice(0, 12);
  const columns = keys.map((k) => ({ key: k, label: k }));
  return (
    <DataTable
      rows={rows}
      columns={columns}
      {...(onRowClick ? { onRowClick } : {})}
      {...(empty ? { empty } : {})}
    />
  );
}

export const Empty = ({ children }: { children: ReactNode }) => (
  <div className="rounded-md border border-dashed border-border p-6 text-center text-xs text-muted">
    {children}
  </div>
);

export function ErrorBox({ error }: { error: unknown }) {
  const e = error instanceof ApiError ? error : null;
  if (e?.status === 501)
    return (
      <div className="rounded-md border border-algo/40 bg-algo-dim/40 p-3 text-xs text-algo">
        <div className="font-semibold">Optimizer not installed on this branch</div>
        <div className="mt-1 text-muted">
          The backend answered 501 ({e.detail}). Blame, repair and fit delegate to <code>operad.train</code> /{" "}
          <code>operad.optim</code>, which ship with the optimizer stack.
        </div>
      </div>
    );
  return (
    <div className="rounded-md border border-err/40 bg-err-dim/40 p-3 font-mono text-xs text-err">
      {e ? `${e.status} · ${e.detail}` : String(error)}
    </div>
  );
}

export function Query<T>({
  q,
  children,
}: { q: { data: T | undefined; error: unknown; isLoading: boolean }; children: (data: T) => ReactNode }) {
  if (q.error) return <ErrorBox error={q.error} />;
  if (q.isLoading || q.data === undefined) return <div className="p-4 text-xs text-muted">Loading…</div>;
  return <>{children(q.data)}</>;
}

export function Drawer({
  title,
  onClose,
  children,
  width = "w-[min(560px,100vw)]",
}: { title: ReactNode; onClose: () => void; children: ReactNode; width?: string }) {
  return (
    <aside
      className={cx(
        "fixed inset-y-0 right-0 z-50 flex flex-col border-l border-border-strong bg-bg-1 shadow-2xl",
        width,
      )}
    >
      <header className="flex items-center justify-between gap-2 border-b border-border px-4 py-2">
        <div className="min-w-0 truncate text-sm font-semibold">{title}</div>
        <Button variant="ghost" onClick={onClose} aria-label="Close">
          <X size={14} />
        </Button>
      </header>
      <div className="flex-1 space-y-3 overflow-auto p-4">{children}</div>
    </aside>
  );
}

export const PageTitle = ({ children, actions }: { children: ReactNode; actions?: ReactNode }) => (
  <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
    <h1 className="text-base font-semibold">{children}</h1>
    {actions}
  </div>
);
