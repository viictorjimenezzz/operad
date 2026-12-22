# apps-uthereal

`apps-uthereal` runs uthereal's `selfserve` chat workflow ("Artemis") on the operad engine and closes
a human-feedback prompt-fixing loop over it:

```text
run -> show -> feedback -> blame -> fix -> verify
```

The 9 leaf prompts are loaded from the selfserve YAMLs (no `uthereal_*` imports). Every LLM and
retrieval call goes through operad's effect boundary into one cassette per run, so everything after
`run` replays at $0 except the leaf being fixed and what runs after it.

## Layout

```
apps_uthereal/
  workflow.py   # Artemis: declarative Module graph (Guard / Sequential / Step / Retrieve) over a Turn state
  leaves.py     # YAML <-> operad Agent (`Leaf`), tier mapping, lossless dump of task/rules
  retrieval.py  # RetrievalClient protocol, HttpRetrieval (/retrieve API), effect-wrapped calls
  cli.py        # the six commands
  schemas/      # vendored selfserve input/output models (drift: `make schemas-check`)
```

The graph and its trace paths are documented at the top of [`workflow.py`](apps_uthereal/workflow.py).
Traces are the engine's `WorkflowTrace` ([`operad/runtime/trace.py`](../../operad/runtime/trace.py)).

## Quick start

```bash
export UTHEREAL_SELFSERVE_ROOT=/path/to/uthereal_workflow/agentic_workflows/chat/selfserve
export GATEWAYS_AI_TOKEN=...            # operad's GatewaysAI backend
make -C apps/uthereal demo              # DIRECT_ANSWER demo entry; no RAG service needed
```

## Commands

| Command | Does |
|---|---|
| `run --entry E.json [--cassette-mode record\|replay\|record_missing] [--rag-base-url URL] [--selfserve-root P]` | Run one `DatasetEntry`; writes `input.json`, `run.json` (`WorkflowOutput` + trace), `cassette.jsonl`. |
| `show --run ID [--frame STEP]` | Print the answer and every leaf / retrieval frame. |
| `feedback --run ID [--no-editor]` | Write `feedback.json` (`critique`, `desired_behavior`, `target`, `severity`) in `$EDITOR`. |
| `blame --run ID [--target STEP]` | `operad.optim.Blamer` (plus Artemis routing rules) -> `blame.json` (`BlameVerdict`, editable). `--target` / `feedback.target` skip the LLM. |
| `fix --run ID [--dry-run]` | `operad.train.repair` on the blamed leaf's `task`, gated by a rubric judge of the critique; an accepted patch is written to the YAML (`fix.json` records the diff). |
| `verify --run ID` | Re-run from the YAMLs on disk; `verify.json` lists steps that needed live calls (none when the YAML round trip is exact). |

`ID` is any unique prefix of the entry id under `.uthereal-runs/`.

## Tests

```bash
cd apps/uthereal && uv run --no-sync pytest tests -q
```

Offline: the real YAML fixtures and the real GatewaysAI/effect/cassette path, with only the HTTP
post faked (`tests/conftest.py`).
