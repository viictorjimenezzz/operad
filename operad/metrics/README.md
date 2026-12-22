# operad.metrics — pluggable scorers

A `Metric` is anything with an async `score(predicted, expected) ->
float` method; the ones here are deterministic Python (cheap, exact).
LLM judges and full-context criteria live in
[`../optim/losses/`](../optim/losses/) (`RubricJudgeLoss`).
`CostTracker` is a special-case observer-style aggregator — sums
per-run micro-USD cost across the observer registry rather than scoring
a single prediction. Its price table (live `127.0.0.1:18443` rates) is
a fallback only: a live `cost_microusd` on the output always wins.

Metrics are the feedback signal that closes every algorithm loop and
every fit loop.

---

## Files

| File                | Role                                                                             |
| ------------------- | -------------------------------------------------------------------------------- |
| `metric.py`         | The `Metric` protocol plus `ExactMatch` and `JsonValid`.                         |
| `regex.py`          | `RegexMetric` — contains, regex match, and regex count over one field.           |
| `latency.py`        | `Latency`.                                                                       |
| `rouge.py`          | `Rouge` — F1 over text fields.                                                   |
| `cost.py`           | `CostTracker` — observer-style aggregator across runs.                           |

## Public API

```python
from operad.metrics import (
    Metric,
    ExactMatch, RegexMetric, JsonValid, Rouge, Latency,
    CostObserver, CostTracker, Pricing, cost_estimate,
)
```

## Smallest meaningful examples

**Deterministic.**

```python
from operad.metrics import ExactMatch
em = ExactMatch()
score = await em.score(predicted=A(answer="4"), expected=A(answer="4"))   # 1.0
```

## How to extend

A new metric satisfies the `Metric` protocol:

```python
from operad.metrics import Metric

class MyMetric:
    async def score(self, predicted, expected) -> float:
        return ...
```

That's the whole contract.

`AggregatedMetric` (in [`../benchmark/`](../benchmark/README.md))
reduces a list of per-row scores via `mean`/`median`/`min`/`max`/`sum`
when you want a multi-row summary metric.

## Related

- [`../benchmark/`](../benchmark/README.md) — `evaluate(agent, ds,
  metrics)` is the canonical entry point.
- [`../optim/losses/`](../optim/losses/) — `Criterion`s over a full
  `EvalContext`; [`../eval/`](../eval/) aggregates them into a `Scorecard`.
- [`../algorithms/`](../algorithms/README.md) — algorithms take
  metrics as parameters for inner-loop selection.
- Top-level [`../../INVENTORY.md`](../../INVENTORY.md) §8 — full
  metric catalog.
