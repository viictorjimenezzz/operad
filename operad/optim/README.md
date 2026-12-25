# operad.optim

`operad.optim` holds the parts that turn a failing run into a safe prompt edit. The `Blamer` finds the faulty node. `pullback` turns the blame into per-parameter critiques. `propose` asks a rewrite agent for a new value. `apply_rewrite` writes it, with guards. The criteria in `operad.optim.losses` score runs. `operad.train` drives these parts. Contracts: [C4](../../.conductor/foundry-workflows/01-CONTRACTS.md).

## Public names

Import from `operad.optim`.

| Name | Kind | What it does | Key arguments |
|---|---|---|---|
| `Blamer` | dataclass | Finds the earliest faulty node of a failing run. Rules first, LLM second. | `llm=None`, `pass_threshold=0.8`; `blame(ctx, outcome, critique=None)` |
| `BlamerAgent` | agent | Default LLM blamer. Pass it as `Blamer(llm=...)`. | `config` |
| `BlameVerdict` | model | Result of blame. `kind` is `node`, `data_gap`, `control_flow`, `external_service` or `no_fault`. | `kind`, `target_paths`, `targeted_critiques`, `failure_tag`, `rationale`, `severity` |
| `BlameInput`, `BlameDecision` | models | Input and output of `BlamerAgent`. | none |
| `FailureTag`, `FAILURE_TAGS` | type, set | Closed list of failure tags. | none |
| `PASS_THRESHOLD` | constant | Default pass bar. A run passes if it has no veto and `score >= bar`. | none |
| `pullback` | function | Maps one `BlameVerdict` to `{param_path: TextualGradient}`. Merges multi-target node credits and targets `.config` on `capacity`. | `verdict`, `trace`, `params` |
| `step_up_config` | function | Returns the next effort or tier step up for a `capacity`-blamed `.config` value, or `None` at ceiling. | `value` |
| `PROMPT_KINDS`, `TAG_KINDS` | constants | Parameter kinds a gradient may edit, by default and by failure tag (`capacity` maps to `{"config"}`). | none |
| `TextualGradient` | model | A critique with a severity. Severity 0 means no update. | `message`, `by_field`, `severity=1.0`, `target_paths` |
| `propose` | async function | Asks a rewriter for a new value of one parameter. Runs one shrink-retry turn if over the growth cap before rejecting. | `rewriter`, `param`, `gradient`, `failures`, `anchors`, `contrasts=()`, `path=None` |
| `RewriteAgent`, `RewriteInput`, `RewriteOutput` | agent, models | Default rewriter and its contract. | `config` |
| `apply_rewrite` | function | The only write path. Checks the guards. Writes. Rolls back on failure. Returns a `Rewrite`. | `wf`, `path`, `new_value`, `guard`, `lock` |
| `Rewrite` | dataclass | One applied edit. | `path`, `old`, `new` |
| `RewriteRejected` | exception | A guard rejected the edit. | none |
| `LeakageGuard` | dataclass | Rejects text that copies train content. | `from_samples(train)`, `check(text)` |
| `PinnedLock` | dataclass | Detects a change to pinned rules. | `capture(wf)`, `verify(wf)` |
| `RULES_CONSTRAINT`, `RULES_MIN_CAP` | constants | At most 8 rules, each at most 280 characters. `RULES_MIN_CAP` (840) sets the minimum growth cap for `rules`. | none |
| `draft_loss` | async function | Top-level alias of `operad.optim.losses.draft_rubric_loss`. | `task`, `examples`, `drafter`, `judge`, `pass_threshold=0.8` |
| `BootstrapExampleMiner` | dataclass | Mines demos from passing train runs. | `k=3`, `max_tokens=350`, `writer_max_tokens=1600`, `pass_threshold=0.8`; `mine(node_path, runs, train_ids=...)` |
| `Demo` | model | One mined example. | `sample_id`, `input`, `output`, `tags` |
| `hard_anchors` | function | Picks the hardest passing runs at a node, per failing stratum. Same-stratum runs come first. Runs from other strata fill the rest. | `node`, `passing`, `failing`, `k=3` |

### Criteria: `operad.optim.losses`

A criterion is any `async (EvalContext) -> EvalOutcome`. The `Criterion` protocol adds `name` and `veto`.

| Name | What it does | Key arguments |
|---|---|---|
| `CitationGroundingLoss` | Finds fabricated `[C#]` / `[T#]` markers and quotes that drift from their source. A `[T#]` source is one table row. If `ctx.tables` is None, it does not check `[T#]`. Vetoes by default. | `veto=True`, `text_of=all_text` |
| `RubricJudgeLoss` | Scores with an LLM judge against a rubric. | `judge`, `rubric`, `pass_threshold=0.8`, `name="rubric_judge"` |
| `draft_rubric_loss`, `draft_loss` | Drafts a rubric with `RubricDrafter`, then returns a `RubricJudgeLoss`. | `task`, `examples`, `drafter`, `judge`, `pass_threshold=0.8` |
| `HumanFeedbackLoss` | Reads ratings from a JSONL file. A sample without a rating is unrated (NaN). | `path` |
| `CompositeCriterion` | Combines criteria. Any veto gives score 0. Else the score is the weighted mean of the rated non-veto scores. If all non-veto scores are NaN, the score is NaN. With only veto criteria, the mean uses the rated veto scores. | `criteria`, `weights=None` |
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
    new = await propose(RewriteAgent(config=cfg), params[path], grad, failures=[ctx.input], anchors=[], path=path)
    apply_rewrite(wf, path, new, guard=guard, lock=lock)
```

Most callers use [`operad.train`](../train/README.md) instead. It does these steps with gates.

## Guarantees

| Rule | Behavior |
|---|---|
| Growth cap | `propose` measures `rules` as the rules joined by newlines, not their JSON. A `rules` value may have at most `max(1.2 x old, old + 560, 840)` characters (`RULES_MIN_CAP=840` gives empty or minimal seeds room for three full rules). A `text` value (`task`) may have at most `min(max(2 x old, 400), max(1.2 x old, old + 280))` characters. If a draft exceeds the cap, `propose` runs one automatic shrink-retry turn with the overshoot count before raising `RewriteRejected`. |
| Pinned rules | `apply_rewrite` re-checks `wf.pinned_rules_digest()` after each write. It restores the old value if the digest changed. |
| Valid values | `apply_rewrite` checks the constraint and `LeakageGuard` before it writes. If `Param.write` raises `ValueError` (or a pydantic `ValidationError`), it restores the old value and raises `RewriteRejected`. |
| General rules | `RewriteAgent` writes general procedural or structural rules. It must not write facts, names, IDs or numbers from the cases. |
| Precision | `RewriteAgent` prefers to tighten, replace or prune rules, not to add directives. It gets one contrast per failure: the critique, the failure output length and the mean anchor output length. If the failures show false positives, long output or too many loops, it makes the instructions shorter. |
| Images | Helper prompts (judge, blamer, rewriter) and `LeakageGuard` read inputs with `ImagePart` data redacted. The miner skips frames whose input holds an `ImagePart`. |
| Leakage | `LeakageGuard` rejects train entities, ID-like tokens, gold numbers and 5-word question n-grams. It skips `config`. |
| Examples | An `examples` value is accepted only if each item carries a train `sample_id`. `propose` never rewrites `examples`, `config`, or a `hyper` / `float` knob without a constraint. |
| Rule cap | A `rules` value has at most 8 rules of at most 280 characters. |
| Demos | The miner uses passing train runs only. It raises on a sample id outside `train_ids`. |
| Abstention | Only a `node` verdict yields gradients. Other kinds give `{}`. A passing or unrated (NaN, no veto) run is `no_fault`. A run paused at an `ApprovalGate` is `control_flow`, never a node fault. |
| External outage | A frame or run error is an outage in two cases. It is the engine's `external_service:` stamp. Or it is the text of an error that `is_external_error` accepts (status 0, 408, 429 or 5xx, timeout, transport). The verdict is `external_service` on the first failing leaf. A `degraded:` note on an ok frame (`degraded: trimmed stragglers: N`) is a partial result. It is never an outage, also when N looks like a status code. |
| Sparse blame | A parameter gets a gradient only if its node is blamed and `requires_grad` is true. |
| Node views | The blamer sees each node's prompt, input and output as the first 220 and the last 220 characters. A decision-screen node shows 400 + 400 of prompt and input. Why: a paired test on 41 failing cases gave 95.8% top-1 at 220 + 220 and 87.5% at 600 + 600, at 27% more helper cost. |
| Guard blame | Blame on a `Guard` or its unfired branch goes to the node that made the choice: the latest cognitive or platform node that feeds the guard (`ConfidenceCascade`: `verify`, else `fast`). |
| Multi-hop blame | If a loop stops early at `HopAuditor` or `QueryPlanner` while evidence lacks the answer, `Blamer` blames that node (`decision_boundary` or `retrieval_miss`) instead of abstaining as `data_gap`. |
| Evidence | The data-gap screen reads retrieval outputs only. `PredictNode` and `SolveNode` outputs are not evidence. A numeric-only miss is not a gap if each gold number derives from evidence numbers: one +, -, x, / or percent change, or a unit rescale (thousands, millions, billions) within 0.1%. |
| Determinism | The miner and `pullback` have no randomness. Replay through a cassette gives the same blame, given the same helper outputs. |
