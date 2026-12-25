# operad.train

`operad.train` improves a built workflow. `repair` fixes one failing run. `fit` improves the workflow on a dataset. Both edit the live workflow in place. Both use the blamer and guarded rewrites of [`operad.optim`](../optim/README.md) and the paired bootstrap of [`operad.eval`](../eval/README.md). Contracts: [C4.3](../../.conductor/foundry-workflows/01-CONTRACTS.md).

## Public names

| Name | Kind | What it does | Key arguments |
|---|---|---|---|
| `fit` | async function | Optimizes a workflow on `train`. Selects on `val`. Returns a `FitReport`. | `wf`, `train`, `val`, `criterion`, `mode="quality"`, `steps` (required), `blamer=None`, `rewriter=None`, `minibatch=8`, `seed=0`, `max_cost_microusd=None`, `downshift=None`, `parity="strict"`, `pass_threshold=None` (else `criterion.pass_threshold`, else the blamer's bar), `cassette_path=None`, `on_event=None`, `concurrency=8`, `train_canary=12` |
| `FitReport` | dataclass | Result of `fit`. | `best_workflow`, `pareto_front`, `val_history`, `diffs`, `bootstrapped_examples_count`, `data_gaps`, `spent_microusd`, `val_verdict`, `abstained`, `abstain_reason` |
| `ParetoCandidate` | dataclass | One candidate: its parameter values and its `val` scorecard. | `assignment`, `scorecard` |
| `repair` | async function | Fixes one failing sample. Uses ergonomic defaults (`CitationGroundingLoss`, `Blamer`, `RewriteAgent`, empty `canary`). Returns a `RepairReport`. | `wf`, `sample`, `criterion=None`, `blamer=None`, `rewriter=None`, `guard=None`, `canary=()`, `critique=None`, `pass_threshold=None`, `before_output=None`, `blame=None`, `cassette_path=None`, `on_event=None` |
| `RepairReport` | dataclass | Result of `repair`. | `patched_workflow`, `blame`, `diff`, `before_out`, `after_out`, `canary_scorecard`, `abstained` |
| `blame` | async function | Studio hook. Returns the verdict for one finished output as a dict. No re-run. | `wf`, `output`, `input=None`, `expected=None`, `critique=""`, `score=0.0`, `blamer=None` |
| `calibrate` | function | Returns the lowest `SWEEP` threshold at or above `floor` at which 98% or more of runs pass or escalate. Returns `None` if none does. | `node`, `runs`, `floor=0.0` |
| `default_downshift` | function | Lists cheaper `.config` settings, or lower discrete numeric `HyperParameter` choices (`param` given). Other parameters get `[]`. | `path`, `value`, `param=None` |
| `TIER_LATTICE` | tuple | Model tiers, most expensive first. | none |

## Modes of `fit`

| Mode | Search | Changes | Mode-only arguments |
|---|---|---|---|
| `quality` | Blames failing train runs. Proposes one edit at a time at the worst node cluster, rotating axes. Mines demos as a separate candidate. Steps up `.config` on `capacity` blame. | `task`, `rules`, `criteria`, bounded knobs, `examples`, `config` | `rewriter`, `minibatch`, `train_canary` |
| `pareto` | Calibrates thresholds. Downshifts expensive `.config` tiers and numeric `HyperParameter` knobs. Adds demos and optional 1-step prompt recovery. | `config`, `confidence_threshold`, numeric `hyper`, `examples`, `rules`/`task` (recovery) | `downshift`, `parity`, `rewriter` |

### Quality mode

1. **Split val and calibrate bar (once).** If `val` has 50 samples or more, `fit` splits it into `val_dev` (60% of each stratum) and `val_confirm` (40%). When `pass_threshold` is `None`, `fit` auto-calibrates `bar = clamp(q70(seed_scores), 0.45, 0.80)` so continuous metrics surface failures without starving blame.
2. **Active failure minibatch.** Each step runs a random archive member on `minibatch` train samples, reserving up to 50% of slots for previously failing or unseen train ids (excluding `data_gap` ids).
3. **Collect blame with node-level pooling.** Node verdicts collect per `(node, failure_tag)` cluster and train id. A cluster is ripe at `MIN_BLAMED` (2; 1 if `train` has 1 sample). If no `(node, tag)` cluster is ripe, `fit` pools all tags at the same node (requiring >= 2 ids, dropping to >= 1 after 2 consecutive blame skips). A cluster clears after promotion or `CLUSTER_RETRIES` (3) failed attempts.
4. **One axis per candidate, rotated.** `fit` rotates across proposable parameters of the node (`rules -> text -> criteria -> hyper`) via `select_axis`. On `capacity` blame, `fit` tries `step_up_config` first and falls back to `rules`/`text` at ceiling. `propose` applies the growth cap (`RULES_MIN_CAP=840`) with one shrink-retry turn.
5. **Separate demos.** Mined demos are their own candidate (parent plus demos). They never ride on a text edit. Anchors and demos never come from the train ids that the train canary holds out at this step. A crossover of the two best archive members is also a candidate.
6. **Gate.** Each candidate passes the gates below, cheapest first.

| Gate (`stage`) | Runs | Rejects (`reason`) |
|---|---|---|
| Train canary (`train`) | `train_canary` train samples (default 12; 0 turns it off) outside the minibatch and the cluster, plus the cluster's failures. | A grounding-veto increase, or a held-out mean delta below `-1/k` (`train_canary`). Answers more than 20% longer with delta <= 0 (`length`). Continuous cluster check: rejects (`cluster_fix_rate`) unless `cluster_delta > 0` or (`delta >= 0.02` and `cluster_delta >= 0`). |
| Val canary (`canary`) | A stratified slice of `val_dev`: `max(8, strata)` samples, worst seed stratum first. | A grounding-veto increase, a delta below `-max(0.03, 1/n)` (`n`: slice size), or no budget for the rest of `val_dev` (`canary`). Answers more than 20% longer with a delta of 0 or less (`length`). |
| Full `val_dev` (`val`) | The rest of `val_dev`. | A grounding-veto increase (`grounding_veto`). In-loop stacking promotes on `Green` (`mean_delta > 0`, `p_ge_zero >= 0.85`). |

Why the train canary floor is `-1/k`: a binary score moves in steps of `1/k`. Judge noise alone can flip one sample. Thus one net loss passes and two do not. A candidate that fails a train gate never costs a `val` run. Fewer candidates reach `val`, so `val` selection is less biased.

### Pareto mode

1. **Teacher.** The seed (teacher) runs on `val`. If the budget affords it, it also runs on `train`, for calibration labels, blame counts and demos.
2. **Calibrate.** Each trainable `confidence_threshold` moves to its `calibrate` value, never below its current value. Quality parity and no new grounding veto promote it. It needs no cost cut.
3. **Rank.** Nodes rank by `cost / (1 + min(1, blamed / failing))`, then by latency. Thus expensive, rarely blamed nodes move first.
4. **Step.** A step takes the parameter of the first untried `downshift` move (a `.config` tier downshift or a lower discrete numeric `HyperParameter` choice such as `top_k` or `max_hops`). It evaluates up to `ALTERNATIVES` (2) untried moves of that parameter. Each move starts from the same current candidate. A `.config` move also adds up to 3 demos to `{node}.examples`, if it is trainable. If a `.config` move cuts cost by >= 30% (`RECOVERY_MIN_CUT`) but misses parity by 1–4 pp (`RECOVERY_DROP_LO`..`RECOVERY_DROP_HI`) and a `rewriter` is set, `fit` tries one prompt-recovery rewrite on the moved node. The search never retries a move.
5. **Advance.** A move advances if it keeps quality parity with the teacher on `val` (see Parity) and adds no grounding veto. It must also cut the mean run cost or the p95 `model_latency_ms` against the current candidate. A slower move also needs a p95 of at most `MAX_SLOWDOWN` (1.5) times the teacher's p95 on the same ids. A move that passes parity also runs on `train`. Its cost and p95 then use train and val runs. Else they use val runs only.
6. **Continue.** The search continues from the advanced move with the largest cost cut against the teacher. Moves that satisfy the choice rule (step 7) come first. Each other advanced move sends `skipped` with `reason: "alternative"`. It stays choosable.
7. **Choose.** At the end, `fit` keeps the advanced move (of all steps) with the largest cost cut against the teacher. The move must cut the cost by 0.15 or more (`MIN_COST_CUT`) and have a lower p95 than the teacher, both on the same train and val ids. If no move qualifies, `fit` keeps the candidate the search ended on.

`pareto_front` is the non-dominated set on val mean, val mean cost and val p95 `model_latency_ms`. Its members are the teacher, the non-vetoed calibrated candidate, and each non-vetoed move that cuts the cost by 0.15 or more against the teacher. It keeps at most 6 members, by val mean. `model_latency_ms` reads the gateway latency that the cassette recorded (else the frame latency), so a replay gives the same front. Wall time is never used: a replayed run takes about 0 ms.

### Live prices

`LIVE_PRICE` in [`pareto.py`](pareto.py) holds the measured live µ$ per call, keyed by `(model, reasoning_effort)`. `None` is the gateway default effort. Each price comes from one live call with the same small structured-output prompt. Bold prices are the reference tiers that set the model order. A dash is an effort that the gateway does not accept.

| Model | `None` | `none` | `low` | `medium` | `high` | `xhigh` | `max` |
|---|---|---|---|---|---|---|---|
| `gpt-6.1-sol` | 404 | - | **398** | 414 | 894 | 944 | 2414 |
| `gpt-6.1-terra` | 197 | 192 | **189** | 192 | 197 | 357 | 412 |
| `gpt-5.4-mini` | 186 | 168 | 168 | 289 | 186 | 411 | - |
| `gpt-5.4-nano` | 56 | **66** | 50 | 54 | 53 | 50 | - |
| `gpt-6-luna` | 20 | **20** | 19 | 20 | 31 | 19 | 34 |

`default_downshift` tries the zero-reasoning tiers first, cheapest first (`FAST_TIERS`: `gpt-6-luna`, `gpt-5.4-nano`). A fast move never goes to a model with a higher reference price than the current model. The table is complete. Each move of `default_downshift` from a priced tier goes to a priced tier. The only exception is `s1-decision`, because it is not an LLM call. A test checks this. If you add a tier to the lattice, measure its price and add it.

`projected_cost` scales the moved node's cost share by `min(1, new price / old price)`. If either tier has no price (`s1-decision`, or a model of a custom `downshift`), the ratio is 1. The move then projects at the full cost of the current candidate. This is an upper bound for a move to a tier that is not more expensive. Thus the cap can stop the search early, but it never overspends.

## How to use

1. Build the workflow. Mark the parameters to train with `wf.mark_trainable(...)`.
2. Make disjoint `train` and `val` lists of `Sample`.
3. Create a criterion, a `Blamer` and a rewriter.
4. Call `fit`. Set a cost cap.
5. Read `val_verdict`, `abstained` and `diffs`. If `fit` abstained, the workflow is the seed. Judge a non-empty result once on a locked holdout.
6. For `repair`, build a `LeakageGuard` with `LeakageGuard.from_samples(train)`. Pass the canary samples as `canary`.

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

## Guarantees

| Rule | Behavior |
|---|---|
| In-place edit | `fit` and `repair` change the workflow you pass. `repair` restores the old values on rejection or error. |
| Guarded writes | Every edit goes through `apply_rewrite`. Pinned rules never change. `LeakageGuard` rejects train-derived content. |
| Train-only demos | Demos come from passing train runs only. `fit` raises if `train` and `val` share an id. |
| Repair canary & shortcuts | `repair` promotes a patch only if the sample improves and adds no grounding veto; when `canary` is non-empty, the canary mean must not drop either. Passing `before_output` scores it directly without re-running `wf`; passing `blame` skips the blamer. `repair` edits one axis at a time (`select_axis`) and supports `capacity` `.config` step-up. `propose` gets no anchors, so no canary data leaks into the rewriter. |
| Promotion | In quality mode, in-loop hill-climbing on `val_dev` stacks candidates that achieve `Green` (`mean_delta > 0`, `p_ge_zero >= 0.85`). The final `val_confirm` (or full `val`) gate remains strict: it requires `supported` (`p_ge_zero >= 0.90` and `ci_low > 0`) against the seed. |
| Final abstention | At the end, the best must pass `supported` again against the seed: on `val_confirm`, or on the full `val` if there is no split. If not, `fit` goes back to the seed. Then `diffs` is empty, `abstained` is true, and an `abstained` event is sent. `abstain_reason` tells why, for example `"val_confirm: Yellow"`, or `"val_confirm: budget"` if the confirm runs do not fit the cap. `val_verdict` is the verdict of this final comparison. It is None if nothing was promoted or the confirm runs did not fit. |
| Outages | In quality mode, every paired delta drops a sample on which either run failed with an upstream outage (an `error` outcome whose text the blamer classifies as `external_service`). Such a sample is not paired. It does not count as 0.0. |
| Abstention | A `data_gap`, `control_flow`, `external_service` or `no_fault` verdict gives no edit. `fit` lists `data_gap` ids in `data_gaps`. |
| Budget | `max_cost_microusd` counts live cost only. Cassette-replayed cost is $0. Helper-agent cost counts, also the `judge` leaf of a criterion (`RubricJudgeLoss`, also inside `CompositeCriterion`). `FitReport.spent_microusd` is this live spend. The cap is fail-closed, but one evaluation can overshoot it. `cap <= 0` runs nothing. The projected cost per sample includes the judge's cost. In quality mode, every budget check in the loop keeps back the cost of the final `val_confirm` runs (2 x its size). |
| Parity | Pareto mode, `val` below 50 samples: `mean_delta >= -0.010`. A move that adds demos and cuts the cost by 0.40 or more against the current candidate needs only `mean_delta >= -max(0.06, 2/n)`. 50 samples or more, `parity="strict"` (deterministic metric): `ci_low >= -0.010`, the same bar as the Studio Gate 5 holdout check. 50 samples or more, `parity="noisy"` (LLM-judged metric): `ci_low >= -0.030`, and either P(delta >= -0.010) >= 0.50, or `mean_delta >= -0.025` with `ci_high >= 0`. |
| Images | `repair` and `fit` run the workflow on `Sample.input`. They never run it on a trace's redacted `input_dump`. |
| Replay | Pass `cassette_path` to run in `record_missing` mode with `replay_errors=True`. Recorded effects replay at $0. A recorded error also replays. It is not tried again and not overwritten. In `replay` mode, the same workflow and inputs give the same traces and scorecard, also across processes. A missing recording raises `CassetteMiss` with the effect kind and key digest. |
| Events | `on_event` receives JSON-safe dicts with `type` one of `blame`, `proposal`, `candidate`, `promoted`, `rejected`, `skipped`, `abstained`, `done`. A blamer error on one sample sends `rejected` with `reason: "blame"`. That sample abstains (`external_service`). A rewriter error (for example a `GatewayError`) drops only that proposal: `rejected` with `reason: "rewrite"` and the error text. |
