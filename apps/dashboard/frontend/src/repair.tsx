import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2, Rocket, Sparkles, TrendingUp } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  type BlameVerdict,
  type FitBody,
  type JobFacts,
  type Json,
  type RepairBody,
  TERMINAL,
  api,
  jobEventsUrl,
  pick,
} from "./api";
import {
  Button,
  Card,
  Drawer,
  ErrorBox,
  JsonView,
  Pill,
  Stat,
  StatusPill,
  cx,
  fmtMs,
  fmtTime,
  fmtUsd,
  short,
} from "./ui";

export const field =
  "w-full rounded border border-border-strong bg-bg px-2 py-1.5 text-xs outline-none focus:border-accent";

/** A repair/fit job: fetched once, then followed over SSE (`/api/jobs/:id/events`) until `job_end` refetches it. */
export function useJob(jobId: string | undefined) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api.job(jobId ?? ""),
    enabled: !!jobId,
    retry: false,
  });
  const [live, setLive] = useState<Json[]>([]);
  const running = q.data?.status === "running";
  useEffect(() => {
    if (!jobId || !running) return;
    const es = new EventSource(jobEventsUrl(jobId));
    let seen: Json[] = [];
    es.onopen = () => {
      seen = []; // every (re)connect replays the job's log from the start
    };
    const on = (ev: MessageEvent<string>) => {
      seen = [...seen, JSON.parse(ev.data) as Json];
      setLive(seen);
    };
    es.addEventListener("node_end", on);
    es.addEventListener("optim", on);
    es.addEventListener("job_end", () => {
      es.close();
      qc.invalidateQueries({ queryKey: ["job", jobId] });
    });
    return () => es.close();
  }, [jobId, running, qc]);
  return { q, events: running ? live : (q.data?.events ?? []) };
}

/** Budget cap field: "" omits it; anything but whole µUSD is also omitted, but flagged by `capHint`. */
const WHOLE = /^\d+$/;
export const capBody = (cap: string): { max_cost_microusd?: number } =>
  WHOLE.test(cap.trim()) ? { max_cost_microusd: Number(cap.trim()) } : {};
export const capHint = (cap: string) =>
  cap.trim() && !WHOLE.test(cap.trim()) ? "Budget cap ignored: enter a whole number of µUSD." : null;

/** What an `optim` progress event is about (stage, edited paths, scores). */
const about = (e: Json) => {
  const paths = pick(e, "paths");
  const parts = [
    pick(e, "node_class", "stage", "node"),
    pick(e, "path"),
    Array.isArray(paths) && paths.join(", "),
  ];
  const m = num(pick(e, "mean", "canary_mean"));
  const d = num(pick(e, "delta"));
  return [
    ...parts.filter((x) => typeof x === "string" && x),
    m != null && `mean ${m.toFixed(3)}`,
    d != null && `Δ ${d.toFixed(3)}`,
  ]
    .filter(Boolean)
    .join(" · ");
};

/** Live job event log: `node_end` per evaluated invocation, `optim` per optimizer step (blame, candidate, ...). */
export function JobEvents({ events }: { events: Json[] }) {
  if (!events.length) return <div className="text-xs text-muted">No events yet.</div>;
  return (
    <div className="max-h-64 space-y-px overflow-auto font-mono text-[11px]" data-testid="job-events">
      {events.slice(-200).map((e, i) => {
        const st = pick(e, "status");
        const t = String(pick(e, "type", "event") ?? "event");
        return (
          <div key={i} className="flex gap-2">
            <span className={t === "rejected" ? "text-warn" : t === "promoted" ? "text-ok" : "text-muted-2"}>
              {t}
            </span>
            <span className="min-w-0 flex-1 truncate">{about(e)}</span>
            <span className={st === "error" ? "text-err" : "text-muted"}>{String(st ?? "")}</span>
            <span className="text-muted">{fmtMs(num(pick(e, "latency_ms")))}</span>
            <span className="text-muted">{fmtUsd(num(pick(e, "cost_microusd")))}</span>
          </div>
        );
      })}
    </div>
  );
}
const num = (v: Json | undefined) => (typeof v === "number" ? v : null);

/** Live counters over the job's events: evaluations, spend so far, optimizer candidates / rejections. */
export function JobProgress({ events, cap }: { events: Json[]; cap?: number | null }) {
  const n = (t: string) => events.filter((e) => pick(e, "type") === t).length;
  const evals = events.filter((e) => pick(e, "event") === "node_end");
  const spent = evals.reduce<number>((a, e) => a + (num(pick(e, "cost_microusd")) ?? 0), 0);
  return (
    <div className="grid grid-cols-4 gap-2" data-testid="job-progress">
      <Stat label="evaluations" value={evals.length} />
      <Stat label="spent" value={fmtUsd(spent)} sub={cap ? `cap ${fmtUsd(cap)}` : undefined} />
      <Stat label="candidates" value={n("candidate")} sub={`${n("promoted")} promoted`} />
      <Stat label="rejected" value={n("rejected")} />
    </div>
  );
}

const signed = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(3)}`;

/** Verify facts of a finished job: pinned_rules SHA-256 integrity, before → after mean, vetoes, spend, diffs. */
export function JobFactsView({ result, diffKey }: { result: Json; diffKey: "diff" | "diffs" }) {
  const f = result as unknown as Partial<JobFacts>;
  const rewrites = pick(result, diffKey);
  const pins = f.pinned_rules;
  const nodes = Object.keys(pins?.before ?? {});
  const d = f.delta;
  return (
    <div className="space-y-2" data-testid="job-facts">
      <div className="flex flex-wrap gap-1">
        {pins && (
          <Pill
            tone={pins.intact ? "ok" : "err"}
            title={nodes
              .map((p) => `${p || "(root)"}: ${short(pins.before[p], 12)} → ${short(pins.after[p], 12)}`)
              .join("\n")}
          >
            <span data-testid="pinned-badge">
              🔒 pinned_rules {pins.intact ? "SHA-256 intact" : "CHANGED"} · {nodes.length} node(s)
            </span>
          </Pill>
        )}
        {d && d.before != null && d.after != null && (
          <Pill tone={d.after >= d.before ? "ok" : "err"}>
            {d.metric} {d.before.toFixed(3)} → {d.after.toFixed(3)} ({signed(d.after - d.before)})
          </Pill>
        )}
        {f.grounding_vetoes != null && (
          <Pill tone={f.grounding_vetoes ? "err" : "ok"}>{f.grounding_vetoes} grounding veto(es)</Pill>
        )}
        {f.cost_spent_microusd != null && (
          <Pill tone="accent">
            spent {fmtUsd(f.cost_spent_microusd)} / {fmtUsd(f.cap_microusd)}
          </Pill>
        )}
      </div>
      {(Array.isArray(rewrites) ? rewrites : []).map((r, i) => (
        <RewriteDiff
          key={i}
          path={String(pick(r, "path") ?? "")}
          old={pick(r, "old") ?? null}
          next={pick(r, "new") ?? null}
        />
      ))}
    </div>
  );
}

/** Multi-picker over stored runs; each run can be assigned to one of `slots` (e.g. train / val). */
export function RunPicker<S extends string>({
  slots,
  value,
  onChange,
  filter,
}: {
  slots: S[];
  value: Record<string, S>;
  onChange: (v: Record<string, S>) => void;
  filter?: (r: { run_id: string; digest: string; name: string }) => boolean;
}) {
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs });
  const rows = (runs.data ?? []).filter((r) => TERMINAL.has(r.status) && (!filter || filter(r)));
  const toggle = (id: string, s: S) => {
    const { [id]: cur, ...rest } = value;
    onChange(cur === s ? rest : { ...rest, [id]: s });
  };
  if (runs.error) return <ErrorBox error={runs.error} />;
  if (!rows.length) return <div className="text-xs text-muted">No finished runs to pick from.</div>;
  return (
    <div
      className="max-h-56 space-y-px overflow-auto rounded border border-border p-1"
      data-testid="run-picker"
    >
      {rows.map((r) => (
        <div key={r.run_id} className="flex items-center gap-2 px-1 text-[11px]">
          {slots.map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => toggle(r.run_id, s)}
              className={cx(
                "rounded border px-1 font-mono",
                value[r.run_id] === s
                  ? "border-accent bg-accent-dim text-accent"
                  : "border-border text-muted-2",
              )}
            >
              {s}
            </button>
          ))}
          <span className="font-mono">{short(r.run_id, 10)}</span>
          <span className="truncate text-muted">
            {r.name} · {fmtTime(r.started_at)}
          </span>
        </div>
      ))}
    </div>
  );
}

const idsIn = <S extends string>(v: Record<string, S>, s: S) =>
  Object.entries(v)
    .filter(([, x]) => x === s)
    .map(([id]) => id);

/** 1-click "Promote to `stable`" button for any published candidate digest (resolves workflow name automatically). */
export function PromoteButton({
  digest,
  workflowName,
  to = "stable",
  onClickStop = false,
}: {
  digest: string;
  workflowName?: string | undefined;
  to?: string;
  onClickStop?: boolean;
}) {
  const qc = useQueryClient();
  const wfs = useQuery({
    queryKey: ["workflows"],
    queryFn: api.workflows,
    enabled: !workflowName,
  });
  const resolvedName = workflowName || wfs.data?.find((w) => w.digest === digest)?.name;
  const promote = useMutation({
    mutationFn: () => {
      if (!resolvedName) throw new Error("Workflow name not found for this digest.");
      return api.promote(resolvedName, { ref: digest, to });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["workflows"] });
      qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
  return (
    <span
      className="inline-flex items-center gap-1.5"
      onClick={onClickStop ? (e) => e.stopPropagation() : undefined}
      onKeyDown={onClickStop ? (e) => e.stopPropagation() : undefined}
    >
      {promote.isSuccess ? (
        <Pill tone="ok" data-testid="promoted-badge">
          <Check size={10} /> Promoted to {to}
        </Pill>
      ) : (
        <Button
          variant="primary"
          disabled={!resolvedName || promote.isPending}
          data-testid="promote-stable"
          onClick={() => promote.mutate()}
          title={
            resolvedName ? `Promote ${short(digest, 12)} to ${resolvedName}@${to}` : "Resolving workflow…"
          }
        >
          {promote.isPending ? <Loader2 size={11} className="animate-spin" /> : <Rocket size={11} />}
          Promote to {to}
        </Button>
      )}
      {promote.error && <span className="text-[11px] text-err">{String(promote.error)}</span>}
    </span>
  );
}

/** Line diff of one rewrite: removed lines red, added green, shared lines muted. */
export function RewriteDiff({ path, old, next }: { path: string; old: Json; next: Json }) {
  const lines = (v: Json) => (typeof v === "string" ? v : JSON.stringify(v, null, 2)).split("\n");
  const [a, b] = [lines(old), lines(next)];
  const sa = new Set(a);
  const sb = new Set(b);
  return (
    <div data-testid="repair-diff">
      <div className="mb-1 font-mono text-[11px]">
        <span className="text-accent">{path}</span> <span className="text-muted">old → new</span>
      </div>
      <pre className="max-h-72 overflow-auto rounded border border-border bg-bg p-2 font-mono text-[11px] leading-snug">
        {a
          .filter((l) => !sb.has(l))
          .map((l, i) => (
            <div key={`a${i}`} className="bg-err-dim/50 text-err">
              - {l}
            </div>
          ))}
        {b.map((l, i) => (
          <div key={`b${i}`} className={sa.has(l) ? "text-muted" : "bg-ok-dim/50 text-ok"}>
            {sa.has(l) ? " " : "+"} {l}
          </div>
        ))}
      </pre>
    </div>
  );
}

/** Side-by-side parameter diff for Pareto candidate inspection. */
export function SideBySideDiff({ path, old, next }: { path: string; old: Json; next: Json }) {
  const fmt = (v: Json) => (typeof v === "string" ? v : JSON.stringify(v, null, 2));
  return (
    <div className="space-y-1" data-testid="side-by-side-diff">
      <div className="font-mono text-[11px] text-accent">{path}</div>
      <div className="grid gap-2 md:grid-cols-2">
        <div>
          <div className="mb-0.5 text-[10px] uppercase tracking-wider text-err">Seed (before)</div>
          <pre className="max-h-60 overflow-auto whitespace-pre-wrap rounded border border-err/30 bg-bg p-2 font-mono text-[11px] leading-snug text-muted">
            {fmt(old)}
          </pre>
        </div>
        <div>
          <div className="mb-0.5 text-[10px] uppercase tracking-wider text-ok">Candidate (after)</div>
          <pre className="max-h-60 overflow-auto whitespace-pre-wrap rounded border border-ok/30 bg-bg p-2 font-mono text-[11px] leading-snug text-text">
            {fmt(next)}
          </pre>
        </div>
      </div>
    </div>
  );
}

function Verdict({ v }: { v: BlameVerdict }) {
  return (
    <div className="space-y-2" data-testid="blame-verdict">
      {v.kind === "node" ? (
        <div className="flex flex-wrap items-center gap-1 text-xs">
          Blamed{" "}
          {v.target_paths.map((p) => (
            <Pill key={p} tone="err">
              {p || "(root)"}
            </Pill>
          ))}
          {v.failure_tag && <Pill>{v.failure_tag}</Pill>}
        </div>
      ) : (
        <div className="rounded border border-warn/50 bg-warn-dim/40 p-2 text-xs text-warn">
          Blamer abstained: <b>{v.kind.toUpperCase()}</b>: no single trainable node is at fault.
        </div>
      )}
      <div className="flex items-center gap-2 text-[11px] text-muted">
        severity
        <span className="inline-block h-1.5 w-24 rounded bg-bg-3">
          <span className="block h-1.5 rounded bg-err" style={{ width: `${v.severity * 100}%` }} />
        </span>
        <span className="font-mono">{v.severity.toFixed(2)}</span>
      </div>
      {v.rationale && <div className="whitespace-pre-wrap text-xs">{v.rationale}</div>}
      {Object.entries(v.targeted_critiques).map(([p, c]) => (
        <div key={p} className="text-[11px]">
          <span className="font-mono text-accent">{p}</span>: {c}
        </div>
      ))}
    </div>
  );
}

function RepairResult({ result, workflowName }: { result: Json; workflowName?: string | undefined }) {
  const diff = pick(result, "diff");
  const rewrites = Array.isArray(diff) ? diff : [];
  const digest = pick(result, "digest");
  const io = (k: string) => pick(pick(result, k), "predicted");
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {pick(result, "abstained") === true && <Pill tone="warn">abstained</Pill>}
        <Pill tone={rewrites.length ? "ok" : "neutral"}>
          {rewrites.length ? `${rewrites.length} rewrite(s) promoted` : "no patch promoted"}
        </Pill>
        {typeof digest === "string" && (
          <>
            <Link to={`/workflows/${digest}`} className="font-mono text-[11px] text-accent hover:underline">
              patched @repair {short(digest, 12)}
            </Link>
            <PromoteButton digest={digest} workflowName={workflowName} />
          </>
        )}
      </div>
      <JobFactsView result={result} diffKey="diff" />
      {io("after") !== undefined && (
        <div className="grid grid-cols-2 gap-2">
          <JsonView value={io("before") ?? null} className="max-h-40" />
          <JsonView value={io("after") ?? null} className="max-h-40" />
        </div>
      )}
      <details>
        <summary className="cursor-pointer text-[11px] text-muted">RepairReport JSON</summary>
        <JsonView value={result} />
      </details>
    </div>
  );
}

/** Blame → Fix → Verify against the real `operad.train.repair` / `Blamer`. */
export function RepairDrawer({
  runId,
  workflowName,
  onBlamed,
  onClose,
}: {
  runId: string;
  workflowName?: string | undefined;
  onBlamed: (paths: string[]) => void;
  onClose: () => void;
}) {
  const [critique, setCritique] = useState("");
  const [expected, setExpected] = useState("");
  const [canary, setCanary] = useState<Record<string, "canary">>({});
  const body = (verdict?: BlameVerdict): RepairBody => {
    const ids = idsIn(canary, "canary");
    return {
      critique,
      ...(expected.trim() ? { expected } : {}),
      ...(ids.length ? { canary_run_ids: ids } : {}),
      ...(verdict ? { blame: verdict } : {}),
    };
  };
  const blame = useMutation({ mutationFn: () => api.blame(runId, body()) });
  const repair = useMutation({ mutationFn: () => api.repair(runId, body(blame.data)) });
  const { q: job, events } = useJob(repair.data?.job_id);

  const v = blame.data;
  const reportBlame = pick(job.data?.result, "blame") as BlameVerdict | undefined;
  const targets = (reportBlame ?? v)?.target_paths;
  useEffect(() => onBlamed(targets ?? []), [targets, onBlamed]);
  const abstained = v !== undefined && v.kind !== "node";

  return (
    <Drawer title="Blame → Fix → Verify" onClose={onClose}>
      <Card title="Critique">
        <div className="space-y-2">
          <textarea
            className={cx(field, "h-16 resize-y")}
            placeholder="What is wrong with this run's output?"
            value={critique}
            onChange={(e) => setCritique(e.target.value)}
          />
          <input
            className={field}
            placeholder="expected answer (optional)"
            value={expected}
            onChange={(e) => setExpected(e.target.value)}
          />
          <div className="text-[11px] text-muted">Canary runs (must not regress):</div>
          <RunPicker
            slots={["canary"]}
            value={canary}
            onChange={setCanary}
            filter={(r) => r.run_id !== runId}
          />
        </div>
      </Card>
      <Card
        title="1 · Blame"
        actions={
          <Button
            variant="primary"
            disabled={!critique.trim() || blame.isPending}
            onClick={() => blame.mutate()}
          >
            {blame.isPending && <Loader2 size={12} className="animate-spin" />} Blame
          </Button>
        }
      >
        {blame.error ? (
          <ErrorBox error={blame.error} />
        ) : v === undefined ? (
          <div className="text-xs text-muted">
            Attribute this run's failure to a node (or abstain honestly). The blamed node is ringed on the
            graph.
          </div>
        ) : (
          <Verdict v={v} />
        )}
      </Card>

      <Card
        title="2 · Fix"
        actions={
          <Button
            variant="primary"
            disabled={!critique.trim() || repair.isPending || !!repair.data || abstained}
            onClick={() => repair.mutate()}
          >
            {repair.isPending && <Loader2 size={12} className="animate-spin" />} Repair
          </Button>
        }
      >
        {repair.error ? (
          <ErrorBox error={repair.error} />
        ) : !repair.data ? (
          <div className="text-xs text-muted">
            Patch only the blamed node (pinned rules stay immutable), re-score the sample and gate on the
            canary.
          </div>
        ) : (
          <div className="space-y-1 text-xs">
            <div>
              job <span className="font-mono">{repair.data.job_id}</span>{" "}
              <StatusPill status={job.data?.status} />{" "}
              <span className="text-muted">{events.length} events</span>
            </div>
            <JobProgress events={events} />
            <JobEvents events={events} />
          </div>
        )}
      </Card>

      <Card title="3 · Verify">
        {job.error ? (
          <ErrorBox error={job.error} />
        ) : job.data?.status === "error" ? (
          <ErrorBox error={job.data.error ?? "repair failed"} />
        ) : job.data?.result != null ? (
          <RepairResult result={job.data.result} workflowName={workflowName} />
        ) : (
          <div className="text-xs text-muted">The canary verdict and RepairReport diff appear here.</div>
        )}
      </Card>
    </Drawer>
  );
}

/** `wf.fit()`: pick train / val runs, expected answers, rubric/critique, trainable params, mode, steps, budget. */
export function FitDrawer({ digest, name, onClose }: { digest: string; name: string; onClose: () => void }) {
  const nav = useNavigate();
  const wfQ = useQuery({ queryKey: ["workflow", digest], queryFn: () => api.workflow(digest) });
  const [split, setSplit] = useState<Record<string, "train" | "val">>({});
  const [expectedMap, setExpectedMap] = useState<Record<string, string>>({});
  const [critique, setCritique] = useState("");
  const [autoDraft, setAutoDraft] = useState(false);
  const [mode, setMode] = useState<FitBody["mode"]>("quality");
  const [steps, setSteps] = useState("4");
  const [cap, setCap] = useState("");
  const [selectedParams, setSelectedParams] = useState<string[] | null>(null);

  const paramOptions = useMemo(() => {
    const nodes = wfQ.data?.graph.nodes ?? [];
    const out: { path: string; kind: string; defaultOn: boolean }[] = [];
    for (const n of nodes) {
      for (const p of n.trainable_params) {
        const path = n.path ? `${n.path}.${p.name}` : p.name;
        out.push({
          path,
          kind: p.kind,
          defaultOn: p.name === "task" || p.name === "rules" || p.requires_grad,
        });
      }
    }
    return out;
  }, [wfQ.data]);

  const activeParams = useMemo(
    () => selectedParams ?? paramOptions.filter((p) => p.defaultOn).map((p) => p.path),
    [selectedParams, paramOptions],
  );

  const toggleParam = (path: string) => {
    const cur = new Set(activeParams);
    if (cur.has(path)) cur.delete(path);
    else cur.add(path);
    setSelectedParams([...cur]);
  };

  const trainIds = idsIn(split, "train");
  const valIds = idsIn(split, "val");
  const pickedIds = [...trainIds, ...valIds];

  const expectedObj: Record<string, Json> = {};
  for (const id of pickedIds) {
    const raw = (expectedMap[id] ?? "").trim();
    if (raw) {
      try {
        expectedObj[id] = JSON.parse(raw) as Json;
      } catch {
        expectedObj[id] = raw;
      }
    }
  }

  const hasQualitySignal = Boolean(critique.trim()) || Object.keys(expectedObj).length > 0 || autoDraft;

  const draft = useMutation({
    mutationFn: () =>
      api.draftRubric(digest, {
        run_ids: trainIds.length ? trainIds : pickedIds,
        ...(Object.keys(expectedObj).length ? { expected: expectedObj } : {}),
      }),
    onSuccess: (r) => setCritique(r.rubric),
  });

  const body: FitBody = {
    train_run_ids: trainIds,
    val_run_ids: valIds,
    ...(Object.keys(expectedObj).length ? { expected: expectedObj } : {}),
    ...(critique.trim() ? { critique: critique.trim() } : {}),
    ...(autoDraft && !critique.trim() ? { draft_rubric: true } : {}),
    ...(activeParams.length ? { trainable: activeParams } : {}),
    mode,
    steps: Number(steps) || 1,
    ...capBody(cap),
  };

  const fit = useMutation({
    mutationFn: () => api.startFit(digest, body),
    onSuccess: (r) => nav(`/fit/${r.job_id}`),
  });

  return (
    <Drawer title={`Fit · ${name}`} onClose={onClose} width="w-[min(620px,100vw)]">
      <Card title="1 · Runs → train / val samples">
        <div className="mb-1 text-[11px] text-muted">
          Assign finished runs of this workflow to <b>train</b> or <b>val</b> (disjoint).
        </div>
        <RunPicker
          slots={["train", "val"]}
          value={split}
          onChange={setSplit}
          filter={(r) => r.digest === digest || r.name === name}
        />
        {pickedIds.length > 0 && (
          <div className="mt-2 space-y-1.5 border-t border-border pt-2" data-testid="expected-inputs">
            <div className="text-[11px] text-muted">Expected answers (optional, per run):</div>
            {pickedIds.map((id) => (
              <div key={id} className="flex items-center gap-2 text-[11px]">
                <Pill tone={split[id] === "train" ? "accent" : "algo"}>{split[id]}</Pill>
                <span className="w-20 shrink-0 font-mono text-muted">{short(id, 10)}</span>
                <input
                  className={field}
                  placeholder="expected answer or JSON (optional)"
                  value={expectedMap[id] ?? ""}
                  onChange={(e) => setExpectedMap((prev) => ({ ...prev, [id]: e.target.value }))}
                />
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card
        title="2 · Grading rubric & critique"
        actions={
          <Button
            disabled={draft.isPending}
            onClick={() => draft.mutate()}
            title="Use RubricDrafter to draft a grading rubric from the workflow and selected runs"
            data-testid="draft-rubric-btn"
          >
            {draft.isPending ? <Loader2 size={12} className="animate-spin" /> : <Sparkles size={12} />}
            Draft rubric
          </Button>
        }
      >
        <div className="space-y-2">
          <textarea
            className={cx(field, "h-20 resize-y")}
            placeholder="Describe what makes a good answer (grading rubric / critique)…"
            value={critique}
            onChange={(e) => setCritique(e.target.value)}
            data-testid="fit-critique"
          />
          {draft.error && <ErrorBox error={draft.error} />}
          {!hasQualitySignal && (
            <div
              className="rounded border border-warn/50 bg-warn-dim/40 p-2 text-[11px] text-warn"
              data-testid="grounding-only-warning"
            >
              No rubric/critique or expected answers set: fit will score on <b>citation grounding only</b>.
              Enter a rubric, click <b>Draft rubric</b>, or enable auto-draft below.
            </div>
          )}
          {!critique.trim() && (
            <label className="flex cursor-pointer items-center gap-2 text-[11px] text-muted">
              <input type="checkbox" checked={autoDraft} onChange={(e) => setAutoDraft(e.target.checked)} />
              Auto-draft rubric from train samples when fit starts
            </label>
          )}
        </div>
      </Card>

      {paramOptions.length > 0 && (
        <Card title={`3 · Trainable parameters (${activeParams.length}/${paramOptions.length})`}>
          <div className="flex flex-wrap gap-1.5" data-testid="trainable-params">
            {paramOptions.map((p) => {
              const on = activeParams.includes(p.path);
              return (
                <button
                  key={p.path}
                  type="button"
                  aria-pressed={on}
                  onClick={() => toggleParam(p.path)}
                  className={cx(
                    "rounded border px-2 py-0.5 font-mono text-[11px] transition-colors",
                    on
                      ? "border-algo bg-algo-dim text-algo"
                      : "border-border-strong text-muted hover:text-text",
                  )}
                >
                  {on ? "∇ " : ""}
                  {p.path} <span className="opacity-60">({p.kind})</span>
                </button>
              );
            })}
          </div>
        </Card>
      )}

      <Card title="4 · Mode & budget">
        <div className="grid grid-cols-3 gap-2">
          <select className={field} value={mode} onChange={(e) => setMode(e.target.value as FitBody["mode"])}>
            <option value="quality">quality</option>
            <option value="pareto">pareto</option>
          </select>
          <input
            className={field}
            inputMode="numeric"
            title="steps"
            placeholder="steps"
            value={steps}
            onChange={(e) => setSteps(e.target.value.replace(/\D/g, ""))}
          />
          <input
            className={field}
            inputMode="numeric"
            placeholder="max µUSD"
            value={cap}
            onChange={(e) => setCap(e.target.value)}
          />
        </div>
        {capHint(cap) && <div className="mt-1 text-[11px] text-warn">{capHint(cap)}</div>}
      </Card>

      <Button
        variant="primary"
        disabled={!trainIds.length || !valIds.length || fit.isPending}
        onClick={() => fit.mutate()}
      >
        {fit.isPending ? <Loader2 size={12} className="animate-spin" /> : <TrendingUp size={12} />} Start fit
        ({trainIds.length} train / {valIds.length} val)
      </Button>
      {fit.error && <ErrorBox error={fit.error} />}
    </Drawer>
  );
}
