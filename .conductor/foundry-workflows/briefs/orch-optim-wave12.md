# orch-optim — Wave 12 Brief (Gate 1 Breakthrough via Heterogeneous Node Tiering — Chasing 5/5 Vision Gates `PASS`!)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (`feature/workflows-optim`, fast-forwarded to converged trunk `41d1110`, 623/623 tests, 4/5 Gates `PASS`).
**Owned paths:** `operad/{eval,optim,train}/`, `benchmarks/`, `tests/optim/`, `apps/uthereal/`.
**Host status:** Laptop lid is **OPEN** (`AppleClamshellState = No`), `live_bridge` healthy on `:18443`/`:18500`, `28 GiB` disk free, cassettes `150 MB`. Always wrap live runs with `caffeinate -i`, keep `cassettes/` `< 300 MB`, run `tests/` and `apps/uthereal/tests` separately.

---

## Why Wave 12 Exists — The Core Foundry Thesis for Gate 1

Right now **4 of 5 Vision Gates are `PASS`** (`Gate 2 PASS 11/11`, `Gate 3 PASS`, `Gate 4 PASS`, `Gate 5 PASS`, Studio `errors == []`, `0 HIGH / 0 MED / 0 LOW` audit findings).

Look at WHY **Gate 1** is the ONLY non-passing gate (`status=fail`):
- Monolithic Baseline A (`gpt-6-luna` single-agent tool-loop) spends **`1,684 µ$`** on `enterpriserag` (`97.3s` p50 / `271s` p95), **`2,181 µ$`** on `graphrag-medical` (`18.8s` p50 / `37.9s` p95), **`1,989 µ$`** on `frames` (`78.6s` p50 / `190s` p95), and **`720 µ$`** on `t2-ragbench` (`27.7s` p50 / `77.0s` p95).
- Our Wave 6 seeds used **`gpt-6-luna` everywhere** — leaving **`47%–71%` cost headroom** (`612 µ$` vs `1,684 µ$` on enterprise, `625 µ$` vs `2,181 µ$` on graphrag!) while only edging Baseline A by `+1.2 pp` pooled Yellow!
- **Vision Gate 1 (`00-VISION.md` §3.1) explicitly prescribes Heterogeneous Node Tiering:**
  > *"Decisively beats a monolithic single-agent `gpt-6-luna` tool-loop baseline on official deterministic/rubric metrics while achieving lower USD cost and p50/p95 latency via `Map` concurrency and **heterogeneous node tiering**."*
- **The Architectural Insight:** Because structured `Map` + `s1-decision` + `luna(none)`/`nano(none)` retrieval costs only `~150–300 µ$`, a structured DAG can afford a **FRONTIER synthesizer (`gpt-6.1-terra(low)` or `gpt-6.1-sol(low)`) ONLY on the single final `VerifiedSynthesizer` writer node** — STILL costing **`-35% to -60%` LESS** than monolithic `gpt-6-luna` AND running **`-30% to -60%` FASTER**, while decisively crushing `gpt-6-luna` on **QUALITY (`GREEN`!)**!
- PLUS Engine Wave 27's `$0` `ArtifactSidecar.expand(draft)` (which cut cost `-19%` and lifted quality `+3.0 pp` on `val100`!) and Engine Wave 22's `8` Knowledge slots were NEVER active in Wave 6's `enterpriserag` / `graphrag` Gate 1 runs (and W8's `frames` run throttled `SLOTS.limits['knowledge'] = 2`!).

---

## Track A — Fast Val-Only Heterogeneous Node-Tiering Screen (`~$1.00`, Zero Holdout Selection!)

Test **strictly architectural heterogeneous tiering** (keep cheap `luna(none)`/`nano(none)` planner + `s1-decision` screen; upgrade ONLY the single `VerifiedSynthesizer` writer to `gpt-6.1-terra(low)` or `gpt-6.1-sol(low)` — zero prompt overfitting, zero entity leakage!) on existing `val` splits (reusing frozen retrieval cassettes where available so screening is super fast & cheap!):
1. **`enterpriserag` `val100`** (compare `luna` writer vs `gpt-6.1-terra(low)` writer vs `gpt-6.1-sol(low)` writer on frozen retrieval):
   - Check quality lift (`fact_score`), exact mean cost (`must stay << 1,684 µ$`!), model p50/p95 (`must stay << 15.3s / 34.5s`!), and `1.000` citation grounding!
2. **`graphrag-medical` `val40`** (compare `luna` writer vs `gpt-6.1-terra(low)` / `gpt-6.1-sol(low)` writer with `nano(none)` planner + `s1-decision` screen):
   - Check quality lift (`answer_correctness`, target decisively beating Baseline A's `0.551`!), exact mean cost (`must stay << 2,181 µ$`!), model p50/p95 (`must stay << 9.1s / 19.3s`!), and `1.000` grounding!
3. **`frames` `val` (`n=20`)** (compare `terra(low)` / `sol(low)` writer with `straggler_grace_s=5.0` and default `8` Knowledge slots — NOT throttled to `2`!):
   - Check whether wall p50 drops well below Baseline A's `78.6s` AND accuracy beats/matches Baseline A's `0.850` at `< 1,989 µ$`!
4. **`t2-ragbench` `val` (`n=24`)** (optional check: `v2` is already `1.000` on `val` and `0.968` on `holdout` vs A `0.952`; check if `terra(low)`/`sol(low)` writer or W4 Pareto `luna(none)`+3 demos lifts `t2` cleanly while staying `< 720 µ$`!).

---

## Track B — Fair Interleaved Same-Window Gate 1 Live Evaluation (Engine W31 + Heterogeneous Tiering!)

For **EVERY** corpus where Track A shows a clean heterogeneous-tiering quality lift at lower cost and lower latency than Baseline A (pre-registered before running live!), execute a **fair interleaved same-window Gate 1 live run** (`gates.py gate1-live`, `caffeinate -i`, lid open, Engine W31 `8` Knowledge slots + `$0` `ArtifactSidecar.expand` + `straggler_grace_s=5.0`, equal `k` judge votes for both arms):
1. **`enterpriserag` `holdout_fresh` (`n=80`):** Heterogeneous tiered DAG vs Monolithic Baseline A (`gpt-6-luna`).
2. **`graphrag-medical` `holdout_fresh` (`n=60` — or `val40`):** Heterogeneous tiered DAG vs Monolithic Baseline A (`gpt-6-luna`).
3. **`frames` `val` (`n=20`, with `8` Knowledge slots, NOT throttled to `2`!):** Heterogeneous tiered DAG vs Monolithic Baseline A (`gpt-6-luna`).
4. **Update Pooled Stratified Meta-Bootstrap (`evidence/w12_gate1_meta_bootstrap.json`):** Run `gates.py meta` across all healthy latest-wave Gate 1 suites (`t2-ragbench`, `enterpriserag`, `graphrag-medical`, and `frames` if cleanly paired!) and record the exact n-weighted & equal-weighted pooled paired bootstrap + cost/wall/model latency cuts!

### Strict Scientific Honesty Guardrails (NON-NEGOTIABLE)
- **Zero cherry-picking:** Every live Gate 1 arm runs interleaved in the same time window with Baseline A (`gpt-6-luna`). Report exact honest numbers (`Green`, `Yellow`, or `Red`) — never re-run a finished split to shop for a better p-value!
- **Protect Gate 2 (`11/11 PASS`):** Every new val/holdout arm MUST maintain **`citation_grounding_rate = 1.000`** (`0` vetoes) on Engine W31! Verify `scorecards.benchmarks(...)` keeps **Gates 2, 3, 4, and 5 ALL `PASS`** (and flips Gate 1 to `PASS` if all latest-wave rows & pooled meta-bootstrap pass, OR records the exact honest pooled & per-suite improvements!).
- **Lid-sleep safety:** Check `ioreg -r -k AppleClamshellState` before & after each live Gate 1 window; abort cleanly if the lid closes mid-run so latency numbers remain 100% pure!

---

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green (`623/623+`).
3. `ruff check --select F` = `0` findings on owned paths.
4. `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` reports **`errors == []`**, **Gates 2, 3, 4, and 5 ALL `PASS`** (plus honest Gate 1 status!).
5. `benchmarks/foundry_workflows/cassettes/` `< 300 MB` (gzip new cassettes by literal path).
6. Secret scan clean, `git status` clean, zero temporary scripts left behind.
7. Write concise ASD-STE100 report to `.conductor/foundry-workflows/reports/orch-optim-wave12.md` and commit all changes on `feature/workflows-optim`.
