# apps-uthereal

`apps-uthereal` runs uthereal's `selfserve` chat workflow ("Artemis") on the operad engine. It adds a human-feedback loop that fixes prompts:

```text
run -> show -> feedback -> blame -> fix -> verify
```

The app loads the 9 leaf prompts from the selfserve YAMLs. It imports no `uthereal_*` package. Every
LLM and retrieval call goes through operad's effect boundary into one cassette per run. Thus each
command after `run` replays at $0, except the leaf being fixed and the steps after it.

## Layout

```
apps_uthereal/
  workflow.py   # Artemis: declarative Module graph (Guard / Sequential / Step / Retrieve) over a Turn state
  leaves.py     # YAML <-> operad Agent (`Leaf`), tier mapping, lossless dump of task/rules
  retrieval.py  # RetrievalClient protocol, HttpRetrieval (/retrieve API), effect-wrapped calls
  cli.py        # the six commands
  schemas/      # vendored selfserve input/output models (drift: `make schemas-check`)
```

The top of [`workflow.py`](apps_uthereal/workflow.py) documents the graph and its trace paths.
Traces are the engine's `WorkflowTrace` ([`operad/runtime/trace.py`](../../operad/runtime/trace.py)).

## Quick start

```bash
export UTHEREAL_SELFSERVE_ROOT=/path/to/uthereal_workflow/agentic_workflows/chat/selfserve
export GATEWAYS_AI_TOKEN=...            # operad's GatewaysAI backend
make -C apps/uthereal demo              # DIRECT_ANSWER demo entry; no RAG service needed
```

## Commands

| Command | What it does |
|---|---|
| `run --entry E.json [--cassette-mode record\|replay\|record_missing]` | Runs one `DatasetEntry`. Writes `input.json`, `run.json` (`WorkflowOutput` and trace) and `cassette.jsonl`. |
| `show --run ID [--frame STEP]` | Prints the answer and each leaf and retrieval frame. |
| `feedback --run ID [--no-editor]` | Writes `feedback.json` (`critique`, `desired_behavior`, `target`, `severity`) in `$EDITOR`. |
| `blame --run ID [--target STEP]` | Runs `operad.optim.Blamer` with the Artemis routing rules. Writes an editable `blame.json` (`BlameVerdict`). `--target` or `feedback.target` skips the LLM. |
| `fix --run ID [--dry-run]` | Runs `operad.train.repair` on the `task` of the blamed leaf. A rubric judge of the critique gates it. An accepted patch goes into the YAML. `fix.json` records the diff. |
| `verify --run ID` | Runs again from the YAMLs on disk. `verify.json` lists the steps that needed live calls (none if the YAML round trip is exact). |

`run`, `fix` and `verify` also take `--rag-base-url URL` and `--selfserve-root P`. `ID` is any
unique prefix of an entry id under `.uthereal-runs/`.

## Tests

```bash
cd apps/uthereal && uv run --no-sync pytest tests -q
```

Offline tests use the real YAML fixtures and the real GatewaysAI, effect and cassette path. Only
`GatewaysAI._post` is fake (`tests/conftest.py`).
