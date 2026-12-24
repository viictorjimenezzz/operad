# operad.train

`operad.train` improves a built workflow. `repair` fixes one failing run. `fit` improves the workflow on a dataset. Both edit the live workflow in place. Both use the blamer, the guarded rewrites and the paired-bootstrap gates from [`operad.optim`](../optim/README.md) and [`operad.eval`](../eval/README.md). Contracts: [C4.3](../../.conductor/foundry-workflows/01-CONTRACTS.md).

## Public names

| Name | Kind | What it does | Key arguments |
|---|---|---|---|
| `fit` | async function | Optimizes a workflow on `train`. Selects on `val`. Returns a `FitReport`. | `wf`, `train`, `val`, `criterion`, `mode="quality"`, `steps`, `blamer`, `rewriter`, `minibatch=8`, `seed=0`, `max_cost_microusd`, `downshift`, `parity="strict"`, `pass_threshold`, `cassette_path`, `on_event`, `concurrency=8`, `train_canary=12` |
| `FitReport` | dataclass | Result of `fit`. | `best_workflow`, `pareto_front`, `val_history`, `diffs`, `bootstrapped_examples_count`, `data_gaps`, `spent_microusd`, `val_verdict`, `abstained`, `abstain_reason` |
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
| `quality` | Blames failing train runs. Proposes one edit at a time at the worst node. Mines demos from passing train runs as a separate candidate. | `task`, `rules`, `criteria`, bounded knobs, `examples` |
| `pareto` | Calibrates thresholds. Moves expensive nodes to cheaper model tiers. Adds mined demos. | `config`, `confidence_threshold`, `examples` |

Without a `rewriter`, quality mode only mines examples.

Each quality step draws a new train minibatch. Its random seed is `(seed, step)`, and it visits the strata in a random order. Thus each step can find new failing strata. The same `seed` gives the same minibatches.

Quality mode step by step:

1. **Split val.** If `val` has 50 samples or more, `fit` splits it once into `val_dev` (60% of each stratum) and `val_confirm` (40%). The split uses `seed`. The loop selects on `val_dev` only. `val_confirm` stays untouched until the end. A smaller `val` is all `val_dev`.
2. **Blame clusters.** Node verdicts collect across steps, by `(node, failure_tag)` and by train sample id. A later pass of a sample removes its id. `fit` edits a node only when 2 or more different train failures blame the same node and tag. Otherwise the step sends `skipped` with `reason: "min_blamed"`. With 1 train sample, 1 failure is enough. A cluster is cleared when it gives a text edit. If the rewriter's proposal is rejected or fails, the cluster stays for a later step.
3. **One axis per candidate.** `fit` proposes one parameter of the node: `rules` first, then `criteria`, then `task` (`text`), then bounded knobs. It never changes `task` and `rules` in the same candidate. The rewriter gets anchors from all passing train runs so far (all steps), and one contrast per failure: the critique, the failure output length and the mean anchor output length.
4. **Prompt growth.** `propose` rejects a proposal whose text is longer than the parent's text plus 20% or plus a fixed allowance, whichever is more. The allowance is 560 characters (two rules) for `rules` and 280 characters (one rule) for `task`. For `rules`, the text is the rules joined by newlines, not their JSON. The rewriter's constraint states this cap. A rejected proposal sends `rejected` with `reason: "rewrite"` and an `error` that starts with the path and `prompt growth`. Thus a seed with `rules=()` can gain two full 280-character rules per step. The real guards against bloat and noise do not change: the answer-length inflation check, `cluster_fix_rate >= 0.5` and the strict `supported()`.
5. **Separate demos.** Mined demos are their own candidate (parent plus demos). They never ride on a text edit. Demos and contrastive anchors never come from the train samples that the train canary holds out at this step.

The train canary is on by default (`train_canary=12`; set 0 to turn it off). Before the `val` canary, a candidate runs `k` train samples outside the step's minibatch and outside the blamed cluster. The samples come from the strata in turn, and the strata of the blamed failures come last. This slice is always used, also when the failures cover every stratum. The candidate also runs the blamed failures. It is rejected (`rejected`, `stage: "train"`) if one of these is true:

- It adds a grounding veto, or its mean delta against the current best on the same ids is below `-1/k` (`reason: "train_canary"`). Thus one net loss is allowed and two are not. A binary score moves in steps of `1/k`, so a smaller floor such as -0.01 at k=12 rejects on one flipped sample. Judge noise alone can flip one sample.
- Its answers are more than 20% longer and its delta is 0 or less (`reason: "length"`).
- It passes fewer than half of the blamed failures (`reason: "cluster_fix_rate"`). A crossover candidate has no cluster, so this check does not apply to it.

The slice uses the random seed `(seed, step)`. `fit` keeps the train results of the current best, so it runs again only the ids that the best has not run. The cost is up to `k` plus the cluster size per candidate, plus the best's runs on new ids. A candidate that fails here never costs a `val` run, and fewer candidates reach `val`, so `val` selection is less biased.

Pareto mode tries the zero-reasoning tiers first, cheapest first. `LIVE_PRICE` in `pareto.py` holds the measured live price per call: `gpt-6-luna(none)` 20 µ$, `gpt-5.4-nano(none)` 66 µ$, `gpt-6.1-terra(low)` 189 µ$, `gpt-6.1-sol(low)` 398 µ$. These four tiers set the model order. A fast move never goes to a model with a higher price than the current model.

`LIVE_PRICE` is complete. It has a price for each `reasoning_effort` that the gateway accepts, and for the default effort (`None`), of `gpt-6.1-sol`, `gpt-6.1-terra`, `gpt-6-luna`, `gpt-5.4-nano` and `gpt-5.4-mini`. Thus each move of `default_downshift` from a priced tier goes to a priced tier. The only exception is `s1-decision`, because it is not an LLM call. Each price comes from one live call with the same small structured-output prompt. A test checks that the table is complete. If you add a tier to the lattice, measure its price and add it.

## How to use

1. Build the workflow. Mark the parameters to train with `wf.mark_trainable(...)`.
2. Make disjoint `train` and `val` lists of `Sample`.
3. Create a criterion, a `Blamer` and a rewriter.
4. Call `fit`. Set a cost cap.
5. Read `val_verdict`, `abstained` and `diffs`. If `fit` abstained, the workflow is the seed. Judge a non-empty result once on a locked holdout.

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
| Canary | `repair` promotes a patch only if the sample improves, the canary mean does not drop, and no grounding veto appears. `repair` runs the canary only after the sample improves. `fit` runs a canary slice of `val_dev` first. It rejects a candidate that adds a grounding veto, drops below the noise floor (one changed sample), or has answers more than 20% longer with a delta of 0 or less (`reason: "length"`). The train canary comes before it (see above). |
| Promotion | A candidate becomes best only with statistical support on `val_dev` against the current best: P(delta >= 0) >= 0.90 and the lower CI bound > 0, for every sample count. A larger mean alone never promotes. Thus on a small `val`, only a large and consistent gain promotes (for example, 2 wins and 0 losses on 24 samples do not). |
| Final abstention | At the end, the best must pass the promotion rule again, against the seed on `val_confirm` (or on the full `val` if there is no split). If not, `fit` goes back to the seed: `diffs` is empty, `abstained` is true, `abstain_reason` tells why (for example `"val_confirm: Yellow"`, or `"val_confirm: budget"` if the confirm runs do not fit the cap), and an `abstained` event is sent. `val_verdict` is the verdict of this final comparison (None if nothing was promoted). |
| Outages | Every paired delta drops a sample on which either run failed with an upstream outage (an `error` outcome whose text is an `external_service` error, see the blamer). Such a sample is not paired. It does not count as 0.0. |
| Abstention | A `data_gap`, `control_flow`, `external_service` or `no_fault` verdict leads to no edit. `fit` lists `data_gap` ids in `data_gaps`. |
| Budget | `max_cost_microusd` counts live cost only. Cassette-replayed cost is $0. Helper-agent cost counts. The cost of a criterion's `judge` leaf (`RubricJudgeLoss`, also inside `CompositeCriterion`) counts. `FitReport.spent_microusd` is this live spend. The cap is fail-closed; one evaluation can overshoot it. `cap <= 0` runs nothing. The projected cost per sample includes the judge's cost. In pareto mode, a downshift move is projected at its own cost, not at the teacher's cost: the mean run cost of the current candidate, with the share of the moved node multiplied by the `LIVE_PRICE` ratio of the new and old tier (1 if a tier has no price, for example a model of a custom `downshift` or `s1-decision`). Ratio 1 projects the move at the full cost of the current candidate. This is an upper bound for a move to a tier that is not more expensive, so the cap can stop the search early but it never spends too much. Every budget check in the loop keeps back the cost of the final `val_confirm` runs (2 x its size), so the final check is not lost to the cap. |
| Pareto search | The search is non-dominated, not greedy. A move advances if it keeps quality parity with the teacher on `val`, adds no grounding veto, and the current candidate does not dominate it on cost and p95 model latency (`model_latency_ms`). Thus the move must cut the mean run cost or the p95 against the current candidate. Each step moves one parameter. The step evaluates up to 2 untried moves of this parameter (`ALTERNATIVES`), by default the two zero-reasoning tiers. Each move starts from the same current candidate. Thus one step can use up to 2 val runs and 2 train runs, not 1 of each. The budget projects each move at its own cost before its run. If two or more moves advance, the search continues from the move that the Pareto choice rule (below) ranks first. If no move satisfies that rule, it continues from the move with the largest cost cut against the teacher. The Pareto choice can still select the other advanced moves. They are also on the front if they cut the cost by at least 0.15 against the teacher. A move that is slower than the current candidate also needs a p95 of at most 1.5 times the p95 of the teacher on the same samples (`MAX_SLOWDOWN`). Thus a move that cuts 80% of the cost at +2% p95 advances, and a later move on a different node can cut the p95 again. A move with +128% p95 does not advance. Cost and latency use train and val runs, so the p95 uses two times more slow runs than val alone. The search never retries a rejected move. |
| Pareto choice | At the end, `fit` keeps the cheapest advanced candidate (all advanced moves of all steps) that cuts the cost by at least 0.15 (`MIN_COST_CUT`) and has a lower p95 model latency than the teacher. Both comparisons are against the teacher on the same train and val samples. This is the statistic of the Studio Gate 5 holdout check, but one slow sample changes it less. If no candidate satisfies these two conditions, `fit` keeps the last advanced candidate. |
| Pareto front | The front uses the val p95 of `model_latency_ms`, not wall time. A replayed run takes about 0 ms, so wall time is not a cut. A downshift is on the front only if it cuts the cost by at least 0.15 against the teacher. |
| Parity | `val` with fewer than 50 samples: the mean drop is at most 0.010. A distilled move that saves 40% or more can drop more. 50 samples or more, `parity="strict"` (deterministic metric): the lower CI bound is -0.010 or more. 50 samples or more, `parity="noisy"` (LLM-judged metric): the lower CI bound is -0.030 or more, and P(delta >= -0.010) is 0.50 or more, or the mean drop is at most 0.025 with an upper CI bound of 0 or more. With `parity="strict"` and 50 samples or more, the gate is a non-inferiority test on the bootstrap lower bound (`ci_low >= -1 pp`). This is the same bar as the Studio Gate 5 holdout check, so a candidate that loses samples on a small binary split rarely passes. Below 50 samples, the gate uses the mean delta. |
| Images | `repair` and `fit` run the workflow on `Sample.input`. They never run it on a trace's redacted `input_dump`. |
| Replay | Pass `cassette_path` to run in `record_missing` mode with `replay_errors=True`. Recorded effects replay at $0. A recorded error also replays. It is not tried again, and it is not overwritten. In `replay` mode, the same workflow and inputs give the same traces and scorecard, also across processes. A missing recording raises `CassetteMiss` with the effect kind and key digest. |
| Events | `on_event` receives JSON-safe dicts with `type` one of `blame`, `proposal`, `candidate`, `promoted`, `rejected`, `skipped`, `abstained`, `done`. A blamer error on one sample sends `rejected` with `reason: "blame"`. That sample abstains (`external_service`). A rewriter error (for example a `GatewayError`) drops only that proposal: `rejected` with `reason: "rewrite"` and the error text. In pareto mode, an advanced move that the search does not continue from sends `skipped` with `reason: "alternative"`. |

## See also

- [`../eval/README.md`](../eval/README.md): scorecards and bootstrap.
- [`../optim/README.md`](../optim/README.md): blamer, pullback, rewrites, losses.
- [`01-CONTRACTS.md`](../../.conductor/foundry-workflows/01-CONTRACTS.md), section C4.
