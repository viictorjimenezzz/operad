# operad.train

`operad.train` improves a built workflow. `repair` fixes one failing run. `fit` improves the workflow on a dataset. Both edit the live workflow in place. Both use the blamer, the guarded rewrites and the paired-bootstrap gates from [`operad.optim`](../optim/README.md) and [`operad.eval`](../eval/README.md). Contracts: [C4.3](../../.conductor/foundry-workflows/01-CONTRACTS.md).

## Public names

| Name | Kind | What it does | Key arguments |
|---|---|---|---|
| `fit` | async function | Optimizes a workflow on `train`. Selects on `val`. Returns a `FitReport`. | `wf`, `train`, `val`, `criterion`, `mode="quality"`, `steps`, `blamer`, `rewriter`, `minibatch=8`, `seed=0`, `max_cost_microusd`, `downshift`, `parity="strict"`, `pass_threshold`, `cassette_path`, `on_event`, `concurrency=8`, `train_canary=0` |
| `FitReport` | dataclass | Result of `fit`. | `best_workflow`, `pareto_front`, `val_history`, `diffs`, `bootstrapped_examples_count`, `data_gaps`, `spent_microusd`, `val_verdict` |
| `ParetoCandidate` | dataclass | One candidate: its parameter values and its `val` scorecard. | `assignment`, `scorecard` |
| `repair` | async function | Fixes one failing sample. Returns a `RepairReport`. | `wf`, `sample`, `criterion`, `blamer`, `rewriter`, `guard`, `canary`, `critique`, `pass_threshold`, `cassette_path`, `on_event` |
| `RepairReport` | dataclass | Result of `repair`. | `patched_workflow`, `blame`, `diff`, `before_out`, `after_out`, `canary_scorecard`, `abstained` |
| `blame` | async function | Studio hook. Returns the verdict for one finished output as a dict. No re-run. | `wf`, `output`, `input`, `expected`, `critique`, `score`, `blamer` |
| `calibrate` | function | Picks the lowest confidence threshold that keeps recall at 0.98 or more. Returns `None` if none does. | `node`, `runs`, `floor` |
| `default_downshift` | function | Lists cheaper settings for one `.config` parameter. | `path`, `value` |
| `TIER_LATTICE` | tuple | Model tiers, most expensive first. | none |

## Modes of `fit`

| Mode | Search | Changes |
|---|---|---|
| `quality` | Blames failing train runs. Proposes edits at the worst node, all parameters at the same time. Mines demos from passing train runs. | `task`, `rules`, `criteria`, bounded knobs, `examples` |
| `pareto` | Calibrates thresholds. Moves expensive nodes to cheaper model tiers. Adds mined demos. | `config`, `confidence_threshold`, `examples` |

Without a `rewriter`, quality mode only mines examples.

Each quality step draws a new train minibatch. Its random seed is `(seed, step)`, and it visits the strata in a random order. Thus each step can find new failing strata. The same `seed` gives the same minibatches.

The train canary is off by default. Set `train_canary=k` to turn it on. Before the `val` canary, a candidate then runs `k` train samples that are not in the step's minibatch. These samples come from the strata in turn, and the strata of the blamed failures come last. Thus the slice has 2 strata or more, and some of its strata did not cause the edit. The check uses the same rule as the `val` canary, against the current best on the same ids. A rule that fixes only the failing topic and breaks other topics is rejected before it costs a `val` run. The slice uses the random seed `(seed, step)`. `fit` keeps the train results of the current best, so it runs again only the ids that the best has not run. If the slice cannot have 2 strata outside the failing strata, `fit` skips the check.

Pareto mode tries the zero-reasoning tiers first, cheapest first. `LIVE_PRICE` in `pareto.py` holds the measured live price per call: `gpt-6-luna(none)` 20 µ$, `gpt-5.4-nano(none)` 66 µ$, `gpt-6.1-terra(low)` 189 µ$, `gpt-6.1-sol(low)` 398 µ$. A fast move never goes to a model with a higher price than the current model.

## How to use

1. Build the workflow. Mark the parameters to train with `wf.mark_trainable(...)`.
2. Make disjoint `train` and `val` lists of `Sample`.
3. Create a criterion, a `Blamer` and a rewriter.
4. Call `fit`. Set a cost cap.
5. Read `val_verdict` and `diffs`. Judge the result once on a locked holdout.

```python
from operad.eval import Sample
from operad.optim import Blamer, BlamerAgent, RewriteAgent
from operad.optim.losses import CitationGroundingLoss
from operad.train import fit

wf = wf.mark_trainable("*.task", "*.rules")
report = await fit(
    wf, train, val, CitationGroundingLoss(),
    mode="quality", steps=6,
    blamer=Blamer(llm=BlamerAgent(config=cfg)),
    rewriter=RewriteAgent(config=cfg),
    max_cost_microusd=5_000_000,
    cassette_path="runs/fit.jsonl",
)
print(report.val_verdict, [d.path for d in report.diffs], report.spent_microusd)
```

For `repair`, build a `LeakageGuard` with `LeakageGuard.from_samples(train)`. Pass the canary samples as `canary`.

## Guarantees

| Rule | Behavior |
|---|---|
| In-place edit | `fit` and `repair` change the workflow you pass. `repair` restores the old values on rejection or error. |
| Guarded writes | Every edit goes through `apply_rewrite`. Pinned rules never change. `LeakageGuard` rejects train-derived content. |
| Train-only demos | Demos come from passing train runs only. `fit` raises if `train` and `val` share an id. |
| Canary | `repair` promotes a patch only if the sample improves, the canary mean does not drop, and no grounding veto appears. `repair` runs the canary only after the sample improves. `fit` runs a canary slice of `val` first. It rejects a candidate that adds a grounding veto or drops below the noise floor. With `train_canary=k`, a held-out train slice comes first, with the same rule (`rejected`, `reason: "train_canary"`). |
| Strict report | The loop promotes leniently. `FitReport.val_verdict` is a strict paired bootstrap (B=2000) of best against seed on `val`. |
| Abstention | A `data_gap`, `control_flow`, `external_service` or `no_fault` verdict leads to no edit. `fit` lists `data_gap` ids in `data_gaps`. |
| Budget | `max_cost_microusd` counts live cost only. Cassette-replayed cost is $0. Helper-agent cost counts. The cost of a criterion's `judge` leaf (`RubricJudgeLoss`, also inside `CompositeCriterion`) counts. `FitReport.spent_microusd` is this live spend. The cap is fail-closed; one evaluation can overshoot it. `cap <= 0` runs nothing. |
| Pareto gate | A move needs quality parity with the teacher on `val`, a cost cut of at least 0.15, and a lower p95 model latency. Cost and latency cuts use train and val runs. The search never retries a rejected move. |
| Parity | `val` with fewer than 50 samples: the mean drop is at most 0.010. A distilled move that saves 40% or more can drop more. 50 samples or more, `parity="strict"` (deterministic metric): the lower CI bound is -0.010 or more. 50 samples or more, `parity="noisy"` (LLM-judged metric): the lower CI bound is -0.030 or more, and P(delta >= -0.010) is 0.50 or more, or the mean drop is at most 0.025 with an upper CI bound of 0 or more. With `parity="strict"` and 50 samples or more, the gate is a non-inferiority test on the bootstrap lower bound (`ci_low >= -1 pp`). This is the same bar as the Studio Gate 5 holdout check, so a candidate that loses samples on a small binary split rarely passes. Below 50 samples, the gate uses the mean delta. |
| Images | `repair` and `fit` run the workflow on `Sample.input`. They never run it on a trace's redacted `input_dump`. |
| Replay | Pass `cassette_path` to run in `record_missing` mode with `replay_errors=True`. Recorded effects replay at $0. A recorded error also replays. It is not tried again, and it is not overwritten. In `replay` mode, the same workflow and inputs give the same traces and scorecard, also across processes. A missing recording raises `CassetteMiss` with the effect kind and key digest. |
| Events | `on_event` receives JSON-safe dicts with `type` one of `blame`, `proposal`, `candidate`, `promoted`, `rejected`, `skipped`, `done`. A blamer error on one sample sends `rejected` with `reason: "blame"`. That sample abstains (`external_service`). |

## See also

- [`../eval/README.md`](../eval/README.md): scorecards and bootstrap.
- [`../optim/README.md`](../optim/README.md): blamer, pullback, rewrites, losses.
- [`01-CONTRACTS.md`](../../.conductor/foundry-workflows/01-CONTRACTS.md), section C4.
