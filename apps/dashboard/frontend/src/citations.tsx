import type { ReactNode } from "react";
import type { Citation, Json, RunTrace } from "./api";
import { Card, Drawer, JsonView, Pill, cx } from "./ui";

type Audit = RunTrace["grounding_audit"];
export type Verdict = "verified" | "conflict" | "unverified";

export function verdict(alias: string, citations: Citation[], audit: Audit | undefined): Verdict {
  const c = citations.find((x) => x.alias === alias);
  if (!c || audit?.unverified_markers.includes(alias)) return "unverified";
  if (c.quote_verified === false || audit?.quote_mismatches.some((m) => m.alias === alias))
    return "unverified";
  if (c.conflict) return "conflict";
  return "verified";
}

const CHIP: Record<Verdict, string> = {
  verified: "border-ok/50 bg-ok-dim text-ok",
  conflict: "border-warn/50 bg-warn-dim text-warn",
  unverified: "border-err/60 bg-err-dim text-err",
};

const MARKER = /\[([CT]\d+(?:\s*,\s*[CT]\d+)*)\]/g;

/** Renders `[C#]` / `[T#]` markers as clickable evidence chips coloured by grounding verdict. */
export function CitationText({
  text,
  citations,
  audit,
  onOpen,
}: { text: string; citations: Citation[]; audit?: Audit | undefined; onOpen: (alias: string) => void }) {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(MARKER)) {
    const at = m.index ?? 0;
    parts.push(text.slice(last, at));
    for (const alias of (m[1] ?? "").split(/\s*,\s*/)) {
      const v = verdict(alias, citations, audit);
      parts.push(
        <button
          key={`${at}-${alias}`}
          type="button"
          onClick={() => onOpen(alias)}
          title={v}
          className={cx(
            "mx-px inline-flex rounded border px-1 align-baseline font-mono text-[10px] leading-4 hover:brightness-125",
            CHIP[v],
            v === "unverified" && audit?.veto && "animate-pulse",
          )}
        >
          {alias}
        </button>,
      );
    }
    last = at + m[0].length;
  }
  parts.push(text.slice(last));
  return <div className="whitespace-pre-wrap text-[13px] leading-relaxed">{parts}</div>;
}

/** Workflow output: string fields get citation chips, everything else renders as JSON. */
export function OutputView({
  output,
  citations,
  audit,
  onOpen,
}: { output: Json; citations: Citation[]; audit?: Audit | undefined; onOpen: (alias: string) => void }) {
  if (typeof output === "string")
    return <CitationText text={output} citations={citations} audit={audit} onOpen={onOpen} />;
  if (output == null || typeof output !== "object" || Array.isArray(output))
    return <JsonView value={output} />;
  return (
    <div className="space-y-3">
      {Object.entries(output).map(([k, v]) => (
        <div key={k}>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-muted-2">{k}</div>
          {typeof v === "string" ? (
            <CitationText text={v} citations={citations} audit={audit} onOpen={onOpen} />
          ) : (
            <JsonView value={v} />
          )}
        </div>
      ))}
    </div>
  );
}

export function EvidenceDrawer({
  alias,
  citations,
  audit,
  onClose,
}: { alias: string; citations: Citation[]; audit?: Audit | undefined; onClose: () => void }) {
  const c = citations.find((x) => x.alias === alias);
  const v = verdict(alias, citations, audit);
  const win = c?.window == null ? null : typeof c.window === "string" ? { text: c.window } : c.window;
  return (
    <Drawer
      onClose={onClose}
      title={
        <span className="flex items-center gap-2">
          <span className={cx("rounded border px-1.5 font-mono text-xs", CHIP[v])}>{alias}</span>
          {c?.title || "Evidence"}
        </span>
      }
    >
      {!c ? (
        <div className="rounded-md border border-err/50 bg-err-dim/40 p-3 text-xs text-err">
          <b>[{alias}]</b> has no verified binding in this run's sidecar: the marker is fabricated or unbound.
          {audit?.veto && " The grounding audit vetoed this output."}
        </div>
      ) : (
        <>
          <div className="flex flex-wrap gap-1.5">
            <Pill tone={v === "verified" ? "ok" : v === "conflict" ? "warn" : "err"}>{v}</Pill>
            <Pill tone={c.quote_verified ? "ok" : c.quote_verified === false ? "err" : "neutral"}>
              quote {c.quote_verified ? "verified" : c.quote_verified === false ? "mismatch" : "unchecked"}
            </Pill>
            {c.section_path && <Pill>{c.section_path}</Pill>}
          </div>
          <div className="break-all font-mono text-[11px] text-muted" title="citation handle">
            {c.handle}
          </div>
          {c.conflict && (
            <div className="rounded-md border border-warn/50 bg-warn-dim/40 p-3 text-xs text-warn">
              <div className="font-semibold">Authority conflict</div>
              <div className="mt-1 whitespace-pre-wrap">{c.conflict}</div>
            </div>
          )}
          <Card title="Receipt · tier 1">
            <div className="whitespace-pre-wrap text-xs">{c.receipt}</div>
          </Card>
          <Card
            title="Verbatim window · tier 2"
            actions={
              win?.offset != null && (
                <span className="font-mono text-[10px] text-muted-2">
                  @{win.offset}
                  {win.total_chars != null && ` / ${win.total_chars} chars`}
                </span>
              )
            }
          >
            {win ? (
              <blockquote className="whitespace-pre-wrap border-l-2 border-accent/60 pl-3 font-serif text-[13px] leading-relaxed">
                {win.text}
              </blockquote>
            ) : (
              <div className="text-xs text-muted">No verbatim window was read for this citation.</div>
            )}
          </Card>
        </>
      )}
    </Drawer>
  );
}
