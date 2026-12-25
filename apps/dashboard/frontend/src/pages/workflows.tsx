import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Database,
  Download,
  ImagePlus,
  Loader2,
  Lock,
  Play,
  Sparkles,
  TrendingUp,
  Upload,
} from "lucide-react";
import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { type CassetteOption, type Envelope, type GraphNode, type Json, api } from "../api";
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

type SchemaObj = Record<string, Json>;

function asObj(v: Json | undefined): SchemaObj | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as SchemaObj) : null;
}

function resolvePropSchema(prop: SchemaObj, defs: SchemaObj): { schema: SchemaObj; isImage: boolean } {
  const ref = typeof prop.$ref === "string" ? prop.$ref : null;
  if (ref) {
    const defName = ref.split("/").pop() ?? "";
    const resolved = asObj(defs[defName]) ?? prop;
    return { schema: resolved, isImage: defName === "ImagePart" };
  }
  const anyOf = Array.isArray(prop.anyOf) ? prop.anyOf : null;
  if (anyOf) {
    const nonNull = anyOf.map((x) => asObj(x)).find((x) => x && x.type !== "null");
    if (nonNull) return resolvePropSchema(nonNull, defs);
  }
  const props = asObj(prop.properties);
  const isImage = Boolean(props && ("data_base64" in props || "media_type" in props) && "url" in props);
  return { schema: prop, isImage };
}

function defaultForSchema(prop: SchemaObj, defs: SchemaObj): Json {
  if (prop.default !== undefined) return prop.default;
  const { schema, isImage } = resolvePropSchema(prop, defs);
  if (isImage) return null;
  if (Array.isArray(schema.enum) && schema.enum.length) return schema.enum[0] ?? "";
  if (schema.type === "boolean") return false;
  if (schema.type === "integer" || schema.type === "number") return 0;
  if (schema.type === "array") return [];
  if (schema.type === "object") return {};
  return "";
}

function ImageFieldInput({
  value,
  onChange,
}: {
  value: Json;
  onChange: (v: Json) => void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const obj = asObj(value);
  const preview =
    obj && typeof obj.data_base64 === "string"
      ? `data:${typeof obj.media_type === "string" ? obj.media_type : "image/png"};base64,${obj.data_base64}`
      : obj && typeof obj.url === "string"
        ? obj.url
        : null;

  const onFile = (f: File) => {
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result ?? "");
      const m = /^data:(image\/[\w.+-]+);base64,(.*)$/s.exec(dataUrl);
      if (m?.[1] && m[2]) {
        onChange({ data_base64: m[2], media_type: m[1] });
      }
    };
    reader.readAsDataURL(f);
  };

  return (
    <div className="space-y-1.5">
      <input
        ref={fileRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onFile(f);
          e.target.value = "";
        }}
      />
      <div className="flex items-center gap-2">
        <Button onClick={() => fileRef.current?.click()}>
          <ImagePlus size={12} /> {preview ? "Replace image" : "Upload image"}
        </Button>
        {preview && (
          <Button variant="ghost" onClick={() => onChange(null)}>
            Clear
          </Button>
        )}
      </div>
      {preview && (
        <img
          src={preview}
          alt="Uploaded preview"
          className="h-20 w-20 rounded border border-border object-cover"
        />
      )}
    </div>
  );
}

/** Crisp Node Prompt Inspector displaying full parameter values from `GET /api/workflows/{digest}`. */
function NodePromptInspector({ node }: { node: GraphNode }) {
  const reqGrad = new Set(
    node.requires_grad ?? node.trainable_params.filter((p) => p.requires_grad).map((p) => p.name),
  );
  const extraParams = Object.entries(node.params ?? {}).filter(
    ([k]) => !["task", "rules", "examples", "config"].includes(k),
  );
  const configEntries = node.config ? Object.entries(node.config).filter(([, v]) => v != null) : [];

  return (
    <Card
      title={`Node · ${node.path || "(root)"}`}
      actions={<Pill>{node.composite_kind ?? node.node_kind}</Pill>}
    >
      <div className="space-y-3 text-xs" data-testid="node-prompt-inspector">
        <div className="flex flex-wrap items-center gap-1">
          <Pill tone="neutral">{node.class}</Pill>
          {node.model && <Pill tone="algo">{node.model}</Pill>}
          <Pill tone="neutral">
            {node.input_type} → {node.output_type}
          </Pill>
          {[...reqGrad].map((p) => (
            <Pill key={p} tone="algo" data-testid="requires-grad-badge">
              ∇ {p}
            </Pill>
          ))}
        </div>

        {node.role && (
          <div>
            <div className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted-2">Role</div>
            <div className="rounded border border-border bg-bg p-2 text-muted">{node.role}</div>
          </div>
        )}

        {node.task != null && (
          <div>
            <div className="mb-0.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-2">
              Task {reqGrad.has("task") && <Pill tone="algo">trainable</Pill>}
            </div>
            <div className="whitespace-pre-wrap rounded border border-border bg-bg p-2 text-text">
              {node.task}
            </div>
          </div>
        )}

        {node.pinned_rules.length > 0 && (
          <div>
            <div className="mb-0.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-warn">
              <Lock size={10} /> Pinned rules ({node.pinned_rules.length})
              {node.pinned_rules_sha256 && (
                <span className="font-mono text-[10px] text-muted-2">
                  {short(node.pinned_rules_sha256, 12)}
                </span>
              )}
            </div>
            <ul className="space-y-1 rounded border border-warn/40 bg-warn-dim/20 p-2">
              {node.pinned_rules.map((r, i) => (
                <li key={i} className="whitespace-pre-wrap text-[11px] text-text">
                  • {r}
                </li>
              ))}
            </ul>
          </div>
        )}

        {Array.isArray(node.rules) && node.rules.length > 0 && (
          <div>
            <div className="mb-0.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-2">
              Rules ({node.rules.length}) {reqGrad.has("rules") && <Pill tone="algo">trainable</Pill>}
            </div>
            <ul className="space-y-1 rounded border border-border bg-bg p-2">
              {node.rules.map((r, i) => (
                <li key={i} className="whitespace-pre-wrap text-[11px] text-muted">
                  • {r}
                </li>
              ))}
            </ul>
          </div>
        )}

        {Array.isArray(node.examples) && node.examples.length > 0 && (
          <details className="rounded border border-border bg-bg p-2">
            <summary className="cursor-pointer text-[11px] font-semibold text-muted">
              Examples ({node.examples.length})
            </summary>
            <JsonView value={node.examples} className="mt-2 max-h-56" />
          </details>
        )}

        {configEntries.length > 0 && (
          <div>
            <div className="mb-0.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-2">
              Config {reqGrad.has("config") && <Pill tone="algo">trainable</Pill>}
            </div>
            <div className="flex flex-wrap gap-1">
              {configEntries.map(([k, v]) => (
                <Pill key={k} tone="neutral">
                  {k}={typeof v === "string" ? v : JSON.stringify(v)}
                </Pill>
              ))}
            </div>
          </div>
        )}

        {extraParams.length > 0 && (
          <div className="space-y-1.5">
            {extraParams.map(([k, p]) => (
              <div key={k}>
                <div className="mb-0.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-2">
                  {k} {p.requires_grad && <Pill tone="algo">trainable</Pill>}
                </div>
                <JsonView value={p.value} className="max-h-40" />
              </div>
            ))}
          </div>
        )}

        <details>
          <summary className="cursor-pointer text-[11px] text-muted">Raw node JSON</summary>
          <JsonView value={node} className="mt-1 max-h-56" />
        </details>
      </div>
    </Card>
  );
}

function RunForm({
  digest,
  name,
  inputSchema,
  initialCassette,
}: {
  digest: string;
  name: string;
  inputSchema: SchemaObj | undefined;
  initialCassette: string;
}) {
  const nav = useNavigate();
  const cassettesQ = useQuery({ queryKey: ["cassettes"], queryFn: api.cassettes });
  const cassetteNames = useMemo(() => {
    const raw = cassettesQ.data;
    if (!Array.isArray(raw)) return [];
    return raw
      .map((x) => (typeof x === "string" ? x : asObj(x)?.name))
      .filter((x): x is string => typeof x === "string" && x.length > 0);
  }, [cassettesQ.data]);

  const defs = useMemo(() => asObj(inputSchema?.$defs) ?? {}, [inputSchema]);
  const props = useMemo(() => asObj(inputSchema?.properties) ?? {}, [inputSchema]);
  const required = useMemo(
    () =>
      new Set(
        Array.isArray(inputSchema?.required)
          ? inputSchema.required.filter((x): x is string => typeof x === "string")
          : [],
      ),
    [inputSchema],
  );
  const propKeys = Object.keys(props);
  const hasSchemaForm = propKeys.length > 0;

  const [mode, setMode] = useState<"form" | "json">(hasSchemaForm ? "form" : "json");
  const [formVal, setFormVal] = useState<Record<string, Json>>(() => {
    const init: Record<string, Json> = {};
    for (const k of propKeys) {
      const p = asObj(props[k]);
      if (p) init[k] = defaultForSchema(p, defs);
    }
    return init;
  });
  const [text, setText] = useState(() => JSON.stringify(formVal, null, 2) || "{\n  \n}");
  const [cap, setCap] = useState("");
  const [cassettePath, setCassettePath] = useState(initialCassette);
  const [cassetteMode, setCassetteMode] = useState<CassetteOption["mode"]>("replay");
  const [parseError, setParseError] = useState<string | null>(null);
  const [fit, setFit] = useState(false);

  useEffect(() => {
    if (initialCassette) setCassettePath(initialCassette);
  }, [initialCassette]);

  const switchMode = (next: "form" | "json") => {
    if (next === mode) return;
    if (next === "json") {
      setText(JSON.stringify(formVal, null, 2));
      setParseError(null);
    } else {
      try {
        const parsed = JSON.parse(text) as Json;
        const obj = asObj(parsed);
        if (obj) setFormVal(obj);
        setParseError(null);
      } catch (e) {
        setParseError(String(e));
        return;
      }
    }
    setMode(next);
  };

  const run = useMutation({
    mutationFn: (body: { input: Json; max_cost_microusd?: number; cassette?: CassetteOption }) =>
      api.startRun(digest, body),
    onSuccess: (r) => nav(`/runs/${r.run_id}`),
  });

  const submit = () => {
    let payload: Json;
    if (mode === "form") {
      const cleaned: Record<string, Json> = {};
      for (const [k, v] of Object.entries(formVal)) {
        if (v !== null || required.has(k)) cleaned[k] = v;
      }
      payload = cleaned;
      setParseError(null);
    } else {
      try {
        payload = JSON.parse(text) as Json;
        setParseError(null);
      } catch (e) {
        setParseError(String(e));
        return;
      }
    }
    run.mutate({
      input: payload,
      ...capBody(cap),
      ...(cassettePath ? { cassette: { path: cassettePath, mode: cassetteMode } } : {}),
    });
  };

  return (
    <Card
      title="Run"
      actions={
        hasSchemaForm && (
          <div className="flex gap-1">
            {(["form", "json"] as const).map((m) => (
              <Button key={m} variant={mode === m ? "default" : "ghost"} onClick={() => switchMode(m)}>
                {m}
              </Button>
            ))}
          </div>
        )
      }
    >
      <div className="space-y-2.5" data-testid="run-form">
        {mode === "form" && hasSchemaForm ? (
          <div className="space-y-2">
            {propKeys.map((k) => {
              const rawProp = asObj(props[k]) ?? {};
              const { schema, isImage } = resolvePropSchema(rawProp, defs);
              const val = formVal[k] ?? null;
              const desc = typeof rawProp.description === "string" ? rawProp.description : null;
              const setField = (next: Json) => setFormVal((p) => ({ ...p, [k]: next }));
              return (
                <div key={k} className="space-y-0.5">
                  <div className="flex items-center gap-1 text-[11px]">
                    <span className="font-mono text-text">{k}</span>
                    {required.has(k) && <span className="text-err">*</span>}
                    {desc && <span className="truncate text-muted-2">· {desc}</span>}
                  </div>
                  {isImage ? (
                    <ImageFieldInput value={val} onChange={setField} />
                  ) : Array.isArray(schema.enum) ? (
                    <select
                      className={input}
                      value={String(val ?? "")}
                      onChange={(e) => setField(e.target.value)}
                    >
                      {schema.enum.map((opt) => (
                        <option key={String(opt)} value={String(opt)}>
                          {String(opt)}
                        </option>
                      ))}
                    </select>
                  ) : schema.type === "boolean" ? (
                    <label className="flex items-center gap-1.5 text-xs text-muted">
                      <input
                        type="checkbox"
                        checked={Boolean(val)}
                        onChange={(e) => setField(e.target.checked)}
                      />
                      {k}
                    </label>
                  ) : schema.type === "integer" || schema.type === "number" ? (
                    <input
                      type="number"
                      className={input}
                      value={typeof val === "number" ? val : ""}
                      onChange={(e) => setField(e.target.value === "" ? null : Number(e.target.value))}
                    />
                  ) : schema.type === "array" || schema.type === "object" ? (
                    <textarea
                      className={cx(input, "h-16 resize-y font-mono")}
                      value={typeof val === "string" ? val : JSON.stringify(val ?? [], null, 2)}
                      onChange={(e) => {
                        try {
                          setField(JSON.parse(e.target.value) as Json);
                        } catch {
                          setField(e.target.value);
                        }
                      }}
                    />
                  ) : (
                    <textarea
                      className={cx(input, "h-16 resize-y")}
                      placeholder={desc ?? `Enter ${k}…`}
                      value={typeof val === "string" ? val : ""}
                      onChange={(e) => setField(e.target.value)}
                    />
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <textarea
            className={cx(input, "h-40 resize-y font-mono")}
            value={text}
            onChange={(e) => setText(e.target.value)}
            spellCheck={false}
          />
        )}

        <div className="space-y-1 border-t border-border pt-2">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-muted-2">
            Cassette (optional)
          </div>
          <div className="grid grid-cols-[1fr_auto] gap-1.5">
            <select
              className={input}
              value={cassettePath}
              onChange={(e) => setCassettePath(e.target.value)}
              data-testid="cassette-select"
              aria-label="Cassette"
            >
              <option value="">No cassette (live)</option>
              {cassetteNames.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
              {cassettePath && !cassetteNames.includes(cassettePath) && (
                <option value={cassettePath}>{cassettePath}</option>
              )}
            </select>
            {cassettePath && (
              <select
                className={cx(input, "w-32")}
                value={cassetteMode}
                onChange={(e) => setCassetteMode(e.target.value as CassetteOption["mode"])}
                aria-label="Cassette mode"
              >
                <option value="replay">replay</option>
                <option value="record_missing">record_missing</option>
              </select>
            )}
          </div>
        </div>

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
  const [searchParams] = useSearchParams();
  const initialCassette = searchParams.get("cassette") ?? "";
  const q = useQuery({ queryKey: ["workflow", digest], queryFn: () => api.workflow(digest) });
  const [tab, setTab] = useState<"graph" | "spec" | "mermaid">("graph");
  const [sel, setSel] = useState<GraphNode | null>(null);
  return (
    <Query q={q}>
      {(wf) => {
        const wfName = wf.name ?? wf.graph.root;
        return (
          <>
            <PageTitle>
              {wfName} <span className="font-mono text-xs text-muted">{short(digest, 16)}</span>
            </PageTitle>
            <div className="grid gap-4 xl:grid-cols-[1fr_420px]">
              <div className="space-y-3">
                <div className="flex gap-1">
                  {(["graph", "spec", "mermaid"] as const).map((t) => (
                    <Button key={t} variant={tab === t ? "default" : "ghost"} onClick={() => setTab(t)}>
                      {t}
                    </Button>
                  ))}
                </div>
                {tab === "graph" && (
                  <WorkflowGraph graph={wf.graph} onSelect={setSel} className="h-[640px]" />
                )}
                {tab === "spec" && <JsonView value={wf.spec} className="max-h-[640px]" />}
                {tab === "mermaid" && <JsonView value={wf.mermaid} className="max-h-[640px]" />}
              </div>
              <div className="space-y-3">
                <RunForm
                  digest={digest}
                  name={wfName}
                  inputSchema={wf.input_schema}
                  initialCassette={initialCassette}
                />
                {sel && <NodePromptInspector node={sel} />}
              </div>
            </div>
          </>
        );
      }}
    </Query>
  );
}
