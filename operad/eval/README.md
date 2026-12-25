# operad.eval

`operad.eval` scores a workflow on a list of samples. It runs each sample, calls a criterion on the full run context, and returns one `Scorecard`. It also holds the paired statistics that decide if a candidate beats a baseline. [`operad.train`](../train/README.md) uses this package for every comparison. Contracts: [C4](../../.conductor/foundry-workflows/01-CONTRACTS.md).

## Public names

| Name | Kind | What it does | Key arguments |
|---|---|---|---|
| `evaluate` | async function | Runs a workflow on samples. Applies the criterion. Returns a `Scorecard`. | `wf`, `samples`, `criterion`, `baseline=None`, `concurrency=8`, `B=2000`, `seed=0` |
| `Scorecard` | frozen model | Holds the aggregates of one run. | `n`, `mean`, `scores`, `outcomes`, `per_stratum`, `veto_rate`, `citation_grounding_rate`, `cost_microusd_mean`, `cost_microusd_total`, `latency_p50_ms`, `latency_p95_ms`, `vs_baseline`, `verdict` |
| `Sample` | frozen model | One dataset row. `id` is the pairing key. | `id`, `input`, `expected=None`, `stratum="all"`, `tags=()` |
| `EvalContext` | frozen model | Gives a criterion everything about one run. | `sample_id`, `input`, `predicted`, `expected`, `trace`, `citations`, `tables` (`[T#]` tables; None if not recorded), `cost_microusd`, `latency_ms`, `error` |
| `EvalOutcome` | model | The result of one criterion call. | `score`, `gradient`, `veto=False`, `tags` |
| `paired_bootstrap` | function | Compares two score maps on shared ids. Returns a `Bootstrap`. No shared id gives `n=0` and Yellow. | `a`, `b`, `B=2000`, `seed=0` |
| `stats.bootstrap_means` | function | Returns the resampled mean deltas that `paired_bootstrap` reads. | `a`, `b`, `B=2000`, `seed=0` |
| `Bootstrap` | frozen model | Holds the paired difference `a - b`. | `mean_delta`, `ci_low`, `ci_high`, `p_ge_zero`, `n`, `verdict` |
| `Verdict` | type alias | `"Green"`, `"Yellow"` or `"Red"`. | none |
| `assert_disjoint` | function | Raises if two splits share an id. | one keyword per split, for example `train=ids, val=ids` |
| `SplitIntegrityError` | exception | Names the first overlapping pair and the shared ids. | none |
| `matches_quote` | function | Checks that a quote occurs verbatim in a source text. | `quote`, `source_text` |
| `draft_loss` | async function | Re-exported alias of `operad.optim.losses.draft_rubric_loss`. Drafts a rubric and returns a `RubricJudgeLoss`. | `task`, `examples`, `drafter`, `judge`, `pass_threshold=0.8` |

Helpers in `operad.eval.evaluate`: `run_samples` (per-sample `(ctx, outcome)` pairs) and `scorecard` (aggregates those pairs). Use them to evaluate a split in stages. Helpers in `operad.eval.grounding`: `markers` and `quoted` parse `[C#]` / `[T#]` markers and attributed quotes. Helpers in `operad.eval.seam`: `as_text` and `all_text` give the text of a value, with `ImagePart` data redacted.

A criterion is any `async (EvalContext) -> EvalOutcome`. Ready-made criteria live in [`operad.optim.losses`](../optim/README.md).

## How to use

1. Give each sample a unique `id`. Duplicate ids raise `ValueError`.
2. Split your data. Call `assert_disjoint` on the id lists.
3. Choose a criterion.
4. Run `evaluate` on the baseline. Keep its `Scorecard`.
5. Run `evaluate` on the candidate. Pass the baseline scorecard as `baseline`.
6. Read `verdict` and `vs_baseline`.

```python
from operad.eval import Sample, assert_disjoint, evaluate
from operad.optim.losses import CitationGroundingLoss

assert_disjoint(train=[s.id for s in train], val=[s.id for s in val])
criterion = CitationGroundingLoss()  # or any async (EvalContext) -> EvalOutcome
base = await evaluate(wf, val, criterion)
card = await evaluate(candidate_wf, val, criterion, baseline=base)
print(card.verdict, card.vs_baseline.p_ge_zero, card.citation_grounding_rate)
```

## Guarantees

| Rule | Behavior |
|---|---|
| Verdict | Green needs `mean_delta > 0` and `p_ge_zero >= 0.85`. Red needs `mean_delta < 0` and `p_ge_zero <= 0.15`. Else Yellow. |
| Ties | A tie counts half in `p_ge_zero`. |
| Pairing | `vs_baseline` pairs on the baseline's rated ids. An id the baseline rated, but this run left unrated, scores 0.0. |
| Veto | A vetoed sample scores 0.0. |
| Failure | A workflow or criterion that raises scores 0.0 with tag `error`. The run does not stop. The partial trace stays in `EvalContext.trace`. A run that pauses at an `ApprovalGate` fails the same way, with the message `workflow paused at <node_path>`. |
| Priming | As in `Map`: if the workflow has agent prompts that are not warm in this process, the first sample runs alone. The other samples wait for it, at most `OPERAD_PRIMER_MS` (default 400; 0 turns it off). There is no wait for one sample or in cassette replay. |
| Unrated | A NaN score has tag `unrated`. It stays out of `scores` and every mean. |
| Cost | `cost_microusd_total` counts every run, including errored runs and cassette-replayed cost. `cost_microusd_mean` and the latencies count only runs whose workflow finished. |
| Grounding | `citation_grounding_rate` is the share of non-errored samples without a grounding tag. |
| Determinism | The bootstrap uses `seed`. The same inputs give the same verdict. |
