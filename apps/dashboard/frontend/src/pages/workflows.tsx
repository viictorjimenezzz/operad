import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database, Download, Loader2, Play, Sparkles, TrendingUp, Upload } from "lucide-react";
import { type KeyboardEvent, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { type Envelope, type GraphNode, type Json, api } from "../api";
import { WorkflowGraph } from "../graph";
import { FitDrawer, capBody, capHint, field as input } from "../repair";
import {
  Button,
  Card,
  DataTable,
  ErrorBox,
  JsonView,
  PageTitle,
  Pill,
  Query,
  cx,
  fmtTime,
  short,
} from "../ui";

function TagInput({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const t = draft.trim();
    if (t && !value.includes(t)) onChange([...value, t]);
    setDraft("");
  };
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      add();
    } else if (e.key === "Backspace" && !draft) onChange(value.slice(0, -1));
  };
  return (
    <div className={cx(input, "flex flex-wrap items-center gap-1")}>
      {value.map((v) => (
        <button key={v} type="button" onClick={() => onChange(value.filter((x) => x !== v))} title="remove">
          <Pill tone="accent">{v} ×</Pill>
        </button>
      ))}
      <input
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={onKey}
        onBlur={add}
        placeholder={value.length ? "" : "knowledge database ids (Enter to add)"}
        className="min-w-32 flex-1 bg-transparent outline-none"
      />
    </div>
  );
}

/** Foundry databases from `GET /api/knowledge/databases` as toggle chips; free-text when none are discoverable. */
function KnowledgePicker({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const dbs = useQuery({ queryKey: ["knowledge-dbs"], queryFn: api.knowledgeDatabases, retry: false });
  const rows = dbs.data ?? [];
  if (dbs.isLoading) return <div className="text-[11px] text-muted">Discovering knowledge databases…</div>;
  if (!rows.length)
    return (
      <div className="space-y-1">
        <div className="text-[11px] text-muted" data-testid="knowledge-offline">
          No knowledge databases discovered (service offline?). Enter ids manually:
        </div>
        <TagInput value={value} onChange={onChange} />
      </div>
    );
  const toggle = (id: string) =>
    onChange(value.includes(id) ? value.filter((x) => x !== id) : [...value, id]);
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="knowledge-chips">
      {rows.map((db) => {
        const on = value.includes(db.id);
        return (
          <button
            key={db.id}
            type="button"
            aria-pressed={on}
            onClick={() => toggle(db.id)}
            title={db.tables.length ? `DuckDB tables:\n${db.tables.join("\n")}` : "no tabular tables"}
            className={cx(
              "flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs",
              on
                ? "border-accent bg-accent-dim text-accent"
                : "border-border-strong text-muted hover:text-text",
            )}
          >
            <Database size={11} /> {db.id}
            {db.tables.length > 0 && <Pill tone={on ? "accent" : "neutral"}>▦ {db.tables.length}</Pill>}
          </button>
        );
      })}
    </div>
  );
}

function BuildPanel() {
  const qc = useQueryClient();
  const [goal, setGoal] = useState("");
  const [name, setName] = useState("");
  const [knowledge, setKnowledge] = useState<string[]>([]);
  const build = useMutation({
    mutationFn: () => api.fromIntent({ goal, knowledge, ...(name.trim() ? { name: name.trim() } : {}) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["workflows"] }),
  });
  return (
    <Card title="Build from intent">
      <div className="space-y-2">
        <textarea
          className={cx(input, "h-20 resize-y")}
          placeholder="Goal, e.g. 'Answer policy questions citing the governing clause; flag superseded policies'"
          value={goal}
          onChange={(e) => setGoal(e.target.value)}
        />
        <KnowledgePicker value={knowledge} onChange={setKnowledge} />
        <div className="flex gap-2">
          <input
            className={input}
            placeholder="name (optional)"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <Button variant="primary" disabled={!goal.trim() || build.isPending} onClick={() => build.mutate()}>
            {build.isPending ? <Loader2 size={12} className="animate-spin" /> : <Sparkles size={12} />} Build
          </Button>
        </div>
        {build.error && <ErrorBox error={build.error} />}
        {build.data && (
          <div className="space-y-2">
            <div className="text-xs">
              Published <b>{build.data.name}</b>@draft ·{" "}
              <Link className="font-mono text-accent hover:underline" to={`/workflows/${build.data.digest}`}>
                {short(build.data.digest, 12)}
              </Link>
            </div>
            <WorkflowGraph graph={build.data.graph} className="h-[420px]" />
          </div>
        )}
      </div>
    </Card>
  );
}

/** Import a `Module.save` / exported bundle JSON; backend 422s (schema_drift, untrusted imports) show verbatim. */
function ImportControl() {
  const qc = useQueryClient();
  const file = useRef<HTMLInputElement>(null);
  const imp = useMutation({
    mutationFn: async (f: File) => api.importBundle(await f.text()),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["workflows"] }),
  });
  return (
    <div className="mb-3 space-y-2">
      <input
        ref={file}
        type="file"
        accept="application/json,.json"
        data-testid="import-file"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) imp.mutate(f);
          e.target.value = "";
        }}
      />
      <Button onClick={() => file.current?.click()} disabled={imp.isPending}>
        <Upload size={12} /> Import bundle
      </Button>
      {imp.error && <ErrorBox error={imp.error} />}
      {imp.data && (
        <div className="text-xs">
          Imported <b>{imp.data.name}</b>@draft ·{" "}
          <span className="font-mono">{short(imp.data.digest, 12)}</span>
        </div>
      )}
    </div>
  );
}

function EnvelopeChips({ e }: { e: Envelope | null }) {
  if (!e) return null; // the envelope could not bound this spec
  // a per-item path counts once, so a count its kind repeats per item is not a hard bound
  const item = (k: keyof typeof e.per_item, n: number) => `${n}${e.per_item[k] && n ? "+/item" : ""}`;
  const per = Object.entries(e.per_item).map(([k, paths]) => `${k}: ${paths.join(", ")}`);
  return (
    <span
      className="flex flex-wrap gap-1"
      data-testid="envelope-chips"
      title={per.length ? `per item: ${per.join("; ")}` : "hard upper bounds of one run"}
    >
      <Pill>max_llm {item("llm", e.max_llm_calls)}</Pill>
      <Pill>max_know {item("knowledge", e.max_knowledge_calls)}</Pill>
      {e.max_service_calls > 0 && <Pill>max_svc {item("service", e.max_service_calls)}</Pill>}
      {e.models.map((m) => (
        <Pill key={m} tone="accent">
          {m.split("/").pop()}
        </Pill>
      ))}
      {e.has_cascades && <Pill tone="algo">cascade</Pill>}
      {e.has_loops && (
        <Pill tone="algo" title={`max_hops ${e.max_hops}`}>
          loop
        </Pill>
      )}
    </span>
  );
}

export function WorkflowsPage() {
  const nav = useNavigate();
  const q = useQuery({ queryKey: ["workflows"], queryFn: api.workflows });
  return (
    <>
      <PageTitle>Workflows</PageTitle>
      <ImportControl />
      <div className="grid items-start gap-4 xl:grid-cols-[1fr_520px]">
        <Query q={q}>
          {(rows) => (
            <DataTable
              rows={rows}
              onRowClick={(r) => nav(`/workflows/${r.digest}`)}
              empty="No workflows registered yet. Build one from an intent."
              columns={[
                { key: "name", label: "Name", render: (r) => <b>{r.name}</b> },
                {
                  key: "aliases",
                  label: "Aliases",
                  render: (r) => (
                    <span className="flex gap-1">
                      {r.aliases.stable === r.digest && <Pill tone="ok">stable</Pill>}
                      {r.aliases.draft === r.digest && <Pill tone="accent">draft</Pill>}
                    </span>
                  ),
                },
                {
                  key: "digest",
                  label: "Digest",
                  render: (r) => <span className="font-mono">{short(r.digest, 12)}</span>,
                },
                { key: "root", label: "Root", className: "font-mono text-muted" },
                { key: "nodes", label: "Nodes" },
                { key: "envelope", label: "Envelope", render: (r) => <EnvelopeChips e={r.envelope} /> },
                { key: "created_at", label: "Created", render: (r) => fmtTime(r.created_at) },
                {
                  key: "export",
                  label: "",
                  render: (r) => (
                    <a
                      href={`/api/workflows/${r.digest}/bundle`}
                      download
                      onClick={(e) => e.stopPropagation()}
                      className="inline-flex items-center gap-1 text-accent hover:underline"
                      title="download the WorkflowBundle JSON"
                    >
                      <Download size={12} /> Export
                    </a>
                  ),
                },
              ]}
            />
          )}
        </Query>
        <BuildPanel />
      </div>
    </>
  );
}

function RunForm({ digest, name }: { digest: string; name: string }) {
  const nav = useNavigate();
  const [text, setText] = useState("{\n  \n}");
  const [cap, setCap] = useState("");
  const [parseError, setParseError] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: (body: { input: Json; max_cost_microusd?: number }) => api.startRun(digest, body),
    onSuccess: (r) => nav(`/runs/${r.run_id}`),
  });
  const [fit, setFit] = useState(false);
  const submit = () => {
    try {
      const parsed = JSON.parse(text) as Json;
      setParseError(null);
      run.mutate({ input: parsed, ...capBody(cap) });
    } catch (e) {
      setParseError(String(e));
    }
  };
  return (
    <Card title="Run">
      <div className="space-y-2">
        <textarea
          className={cx(input, "h-40 resize-y font-mono")}
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
        />
        <div className="flex gap-2">
          <input
            className={input}
            inputMode="numeric"
            placeholder="budget cap (µUSD, optional)"
            value={cap}
            onChange={(e) => setCap(e.target.value)}
          />
          <Button variant="primary" disabled={run.isPending} onClick={submit}>
            <Play size={12} /> Run
          </Button>
          <Button onClick={() => setFit(true)} title="wf.fit(): cost vs quality frontier">
            <TrendingUp size={12} /> Fit
          </Button>
        </div>
        {capHint(cap) && <div className="text-[11px] text-warn">{capHint(cap)}</div>}
        {parseError && <ErrorBox error={`Invalid JSON input: ${parseError}`} />}
        {run.error && <ErrorBox error={run.error} />}
      </div>
      {fit && <FitDrawer digest={digest} name={name} onClose={() => setFit(false)} />}
    </Card>
  );
}

export function WorkflowPage() {
  const { digest = "" } = useParams();
  const q = useQuery({ queryKey: ["workflow", digest], queryFn: () => api.workflow(digest) });
  const [tab, setTab] = useState<"graph" | "spec" | "mermaid">("graph");
  const [sel, setSel] = useState<GraphNode | null>(null);
  return (
    <Query q={q}>
      {(wf) => (
        <>
          <PageTitle>
            {wf.graph.root} <span className="font-mono text-xs text-muted">{short(digest, 16)}</span>
          </PageTitle>
          <div className="grid gap-4 xl:grid-cols-[1fr_400px]">
            <div className="space-y-3">
              <div className="flex gap-1">
                {(["graph", "spec", "mermaid"] as const).map((t) => (
                  <Button key={t} variant={tab === t ? "default" : "ghost"} onClick={() => setTab(t)}>
                    {t}
                  </Button>
                ))}
              </div>
              {tab === "graph" && <WorkflowGraph graph={wf.graph} onSelect={setSel} className="h-[640px]" />}
              {tab === "spec" && <JsonView value={wf.spec} className="max-h-[640px]" />}
              {tab === "mermaid" && <JsonView value={wf.mermaid} className="max-h-[640px]" />}
            </div>
            <div className="space-y-3">
              <RunForm digest={digest} name={wf.graph.root} />
              {sel && (
                <Card title={`Node · ${sel.path || "(root)"}`}>
                  <JsonView value={sel} />
                </Card>
              )}
            </div>
          </div>
        </>
      )}
    </Query>
  );
}
