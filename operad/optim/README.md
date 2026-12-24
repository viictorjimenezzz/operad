# operad.optim

`operad.optim` holds the parts that turn a failing run into a safe prompt edit. The `Blamer` finds the faulty node. `pullback` turns the blame into per-parameter critiques. `propose` asks a rewrite agent for a new value. `apply_rewrite` writes it, with guards. The criteria in `operad.optim.losses` score runs. `operad.train` drives these parts. Contracts: [C4](../../.conductor/foundry-workflows/01-CONTRACTS.md).

## Public names

Import from `operad.optim`.

| Name | Kind | What it does | Key arguments |
|---|---|---|---|
| `Blamer` | dataclass | Finds the earliest faulty node of a failing run. Rules first, LLM second. | `llm`, `pass_threshold=0.8`; `blame(ctx, outcome, critique=None)` |
| `BlamerAgent` | agent | Default LLM blamer. Pass it as `Blamer(llm=...)`. | `config` |
| `BlameVerdict` | model | Result of blame. `kind` is `node`, `data_gap`, `control_flow`, `external_service` or `no_fault`. | `kind`, `target_paths`, `targeted_critiques`, `failure_tag`, `rationale`, `severity` |
| `BlameInput`, `BlameDecision` | models | Input and output of `BlamerAgent`. | none |
| `FailureTag`, `FAILURE_TAGS` | type, set | Closed list of failure tags. | none |
| `PASS_THRESHOLD` | constant | Default pass bar. A run passes if it has no veto and `score >= bar`. | none |
| `pullback` | function | Maps one `BlameVerdict` to `{param_path: TextualGradient}`. Only blamed nodes get a gradient. | `verdict`, `trace`, `params` |
| `PROMPT_KINDS`, `TAG_KINDS` | constants | Parameter kinds a gradient may edit, by default and by failure tag. | none |
| `TextualGradient` | model | A critique with a severity. Severity 0 means no update. | `message`, `by_field`, `severity`, `target_paths` |
| `propose` | async function | Asks a rewriter for a new value of one parameter. Rejects a value whose text grows by more than 20% or by a fixed allowance, whichever is more (`growth_cap`). The allowance is 560 characters (two rules) for `rules` and 280 characters (one rule) for a `task` (`text`). Rules are measured joined by newlines. A `text` value is also at most twice the current value or 400 characters, whichever is more. The rewriter's constraint states the cap. | `rewriter`, `param`, `gradient`, `failures`, `anchors`, `contrasts` |
| `RewriteAgent`, `RewriteInput`, `RewriteOutput` | agent, models | Default rewriter and its contract. | `config` |
| `apply_rewrite` | function | The only write path. Checks the guards. Writes. Rolls back on failure. Returns a `Rewrite`. | `wf`, `path`, `new_value`, `guard`, `lock` |
| `Rewrite` | dataclass | One applied edit. | `path`, `old`, `new` |
| `RewriteRejected` | exception | A guard rejected the edit. | none |
| `LeakageGuard` | dataclass | Rejects text that copies train content. | `from_samples(train)`, `check(text)` |
| `PinnedLock` | dataclass | Detects a change to pinned rules. | `capture(wf)`, `verify(wf)` |
| `RULES_CONSTRAINT` | constant | At most 8 rules, each at most 280 characters. | none |
| `BootstrapExampleMiner` | dataclass | Mines demos from passing train runs. | `k=3`, `max_tokens=350`, `writer_max_tokens=1600`, `pass_threshold`; `mine(node_path, runs, train_ids=...)` |
| `Demo` | model | One mined example. | `sample_id`, `input`, `output`, `tags` |
| `hard_anchors` | function | Picks the hardest passing runs at a node, per failing stratum. Same-stratum runs come first. Runs from other strata fill the rest, so anchors exist when any passing run has a view at the node. | `node`, `passing`, `failing`, `k=3` |

### Criteria: `operad.optim.losses`

A criterion is any `async (EvalContext) -> EvalOutcome`. It has `name` and `veto`.

| Name | What it does | Key arguments |
|---|---|---|
| `CitationGroundingLoss` | Finds fabricated `[C#]` / `[T#]` markers and quotes that drift from their source. A `[T#]` source is one table row. If `ctx.tables` is None, it does not check `[T#]`. Vetoes by default. | `veto=True`, `text_of` |
| `RubricJudgeLoss` | Scores with an LLM judge against a rubric. | `judge`, `rubric`, `pass_threshold=0.8` |
| `draft_rubric_loss` | Drafts a rubric with `RubricDrafter`, then returns a `RubricJudgeLoss`. | `task`, `examples`, `drafter`, `judge` |
| `HumanFeedbackLoss` | Reads ratings from a JSONL file. | `path` |
| `CompositeCriterion` | Combines criteria. Any veto gives score 0. Else a weighted mean of the rated non-veto scores. If all non-veto scores are NaN (unrated), the score is NaN. | `criteria`, `weights` |
| `Criterion` | Protocol for the above. | none |
| `RubricJudge`, `RubricDrafter` and their input/output models | Helper agents. | `config` |

## How to use

1. Build a failing run. Keep its `EvalContext` and `EvalOutcome` (see [`operad.eval`](../eval/README.md)).
2. Call `Blamer.blame`. Stop if `kind` is not `node`.
3. Call `pullback` with the trace and `dict(wf.named_parameters())`.
4. For each parameter, call `propose`, then `apply_rewrite`.

```python
from operad.optim import (Blamer, BlamerAgent, LeakageGuard, PinnedLock,
                          RewriteAgent, apply_rewrite, propose, pullback)

verdict = await Blamer(llm=BlamerAgent(config=cfg)).blame(ctx, outcome)
params = dict(wf.named_parameters())
guard, lock = LeakageGuard.from_samples(train), PinnedLock.capture(wf)
for path, grad in pullback(verdict, ctx.trace, params).items():
    new = await propose(RewriteAgent(config=cfg), params[path], grad, failures=[ctx.input], anchors=[])
    apply_rewrite(wf, path, new, guard=guard, lock=lock)
```

Most callers use [`operad.train`](../train/README.md) instead. It does these steps with gates.

## Guarantees

| Rule | Behavior |
|---|---|
| Pinned rules | `apply_rewrite` re-checks `wf.pinned_rules_digest()` after each write. It restores the old value if the digest changed. |
| Valid values | If `Param.write` raises `ValueError` (or a pydantic `ValidationError`), `apply_rewrite` restores the old value and raises `RewriteRejected`. |
| General rules | `RewriteAgent` writes general procedural or structural rules. It must not write facts, names, IDs or numbers from the cases. |
| Precision | `RewriteAgent` prefers to tighten, replace or prune rules, not to add directives. It gets one contrast per failure: the critique, the failure output length and the mean anchor output length. If the failures show false positives, long output or too many loops, it makes the instructions shorter. |
| Images | Helper prompts (judge, blamer, rewriter) and `LeakageGuard` read inputs with `ImagePart` data redacted. The miner skips frames whose input holds an `ImagePart`. |
| Leakage | `LeakageGuard` rejects train entities, ID-like tokens, gold numbers and 5-word question n-grams. It skips `config`. |
| Examples | An `examples` value is accepted only if each item carries a train `sample_id`. `propose` never rewrites `examples` or `config`. |
| Rule cap | A `rules` value has at most 8 rules of at most 280 characters. |
| Demos | The miner uses passing train runs only. It raises on a sample id outside `train_ids`. |
| Abstention | Only a `node` verdict yields gradients. Other kinds give `{}`. A run paused at an `ApprovalGate` is `control_flow`, never a node fault. |
| External outage | A frame or run error is an outage if it is the engine's `external_service:` stamp or the text of an `is_external_error` failure (status 0/408/429/5xx, timeout, transport). A `degraded:` note on an ok frame (the engine writes `degraded: trimmed stragglers: N`) is a partial result. It is never an outage, also when N looks like a status code. |
| Sparse blame | A parameter gets a gradient only if its node is blamed and `requires_grad` is true. |
| Node views | The blamer sees each node's prompt, input and output as the first 220 and the last 220 characters. A paired test on 41 fresh failing cases (Wave 6) gave 95.8% top-1 at 220 + 220 and 87.5% at 600 + 600, at 27% more helper cost. Thus the clip stays at 220 + 220. |
| Guard blame | Blame on a `Guard` or its unfired branch goes to the node that made the choice: the latest cognitive or platform node that feeds the guard (`ConfidenceCascade`: `verify`, else `fast`). |
| Evidence | The data-gap screen reads retrieval outputs only. `PredictNode` and `SolveNode` outputs are not evidence. A gold number is in the evidence when it is there in other units (thousands, millions or billions), within 0.1%. |
| Determinism | The miner and `pullback` have no randomness. Replay through a cassette gives the same blame, given the same helper outputs. |

## See also

- [`../eval/README.md`](../eval/README.md): `EvalContext`, scorecards, bootstrap.
- [`../train/README.md`](../train/README.md): `repair` and `fit`.
- [`01-CONTRACTS.md`](../../.conductor/foundry-workflows/01-CONTRACTS.md), section C4.
