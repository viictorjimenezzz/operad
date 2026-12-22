import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2, Circle, Loader2 } from "lucide-react";
import { useEffect } from "react";
import { type Json, TERMINAL, api, pick } from "./api";
import { Button, Card, Drawer, ErrorBox, JsonView, Pill, StatusPill } from "./ui";

const ABSTAIN = new Set(["DATA_GAP", "CONTROL_FLOW", "NO_FAULT"]);
const STAGES = ["blame_done", "patch_proposed", "cassette_replay_done", "canary_verified", "finished"];

export const jobQuery = (jobId: string | undefined) => ({
  queryKey: ["job", jobId],
  queryFn: () => api.job(jobId ?? ""),
  enabled: !!jobId,
  refetchInterval: (q: { state: { data?: { status: string } | undefined } }) =>
    q.state.data && TERMINAL.has(q.state.data.status) ? false : 1500,
});

const stageOf = (e: Json) => String(pick(e, "event", "type", "stage", "kind") ?? "");

/** Blame → Fix → Verify. Delegates to operad.train via the backend; a 501 renders as "optimizer not installed". */
export function RepairDrawer({
  runId,
  onBlamed,
  onClose,
}: { runId: string; onBlamed: (path: string | null) => void; onClose: () => void }) {
  const blame = useMutation({ mutationFn: () => api.blame(runId) });
  const repair = useMutation({ mutationFn: () => api.repair(runId) });
  const job = useQuery(jobQuery(repair.data?.job_id));

  const v = blame.data;
  const kind = String(pick(v, "kind", "verdict", "category") ?? "");
  const path = pick(v, "node_path", "blamed_path", "path");
  useEffect(() => onBlamed(typeof path === "string" ? path : null), [path, onBlamed]);
  const seen = new Set((job.data?.events ?? []).map(stageOf));

  return (
    <Drawer title="Blame → Fix → Verify" onClose={onClose}>
      <Card
        title="1 · Blame"
        actions={
          <Button variant="primary" disabled={blame.isPending} onClick={() => blame.mutate()}>
            {blame.isPending && <Loader2 size={12} className="animate-spin" />} Blame
          </Button>
        }
      >
        {blame.error ? (
          <ErrorBox error={blame.error} />
        ) : v === undefined ? (
          <div className="text-xs text-muted">
            Attribute this run's failure to a single node (or abstain honestly).
          </div>
        ) : (
          <div className="space-y-2">
            {ABSTAIN.has(kind) ? (
              <div className="rounded border border-warn/50 bg-warn-dim/40 p-2 text-xs text-warn">
                Blamer abstained: <b>{kind}</b> — no single trainable node is at fault.
              </div>
            ) : (
              typeof path === "string" && (
                <div className="text-xs">
                  Blamed node <Pill tone="err">{path || "(root)"}</Pill> {kind && <Pill>{kind}</Pill>}
                </div>
              )
            )}
            <JsonView value={v} />
          </div>
        )}
      </Card>

      <Card
        title="2 · Fix"
        actions={
          <Button
            variant="primary"
            disabled={repair.isPending || !!repair.data || (v !== undefined && ABSTAIN.has(kind))}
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
            Propose a patch to the blamed node (pinned rules stay immutable), replay upstream from cassette at
            $0.
          </div>
        ) : (
          <ol className="space-y-1 text-xs">
            {STAGES.map((s) => (
              <li key={s} className="flex items-center gap-2">
                {seen.has(s) ? (
                  <CheckCircle2 size={12} className="text-ok" />
                ) : (
                  <Circle size={12} className="text-muted-2" />
                )}
                <span className={seen.has(s) ? "" : "text-muted"}>{s.replaceAll("_", " ")}</span>
              </li>
            ))}
            <li className="pt-1">
              job <span className="font-mono">{repair.data.job_id}</span>{" "}
              <StatusPill status={job.data?.status} />
            </li>
          </ol>
        )}
      </Card>

      <Card title="3 · Verify">
        {job.error ? (
          <ErrorBox error={job.error} />
        ) : job.data?.result != null ? (
          <JsonView value={job.data.result} />
        ) : (
          <div className="text-xs text-muted">
            The canary verdict and RepairReport appear here when the job finishes.
          </div>
        )}
      </Card>
    </Drawer>
  );
}
