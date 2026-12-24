# orch-optim — Wave 12 Empirical Screen Report (Negative Result — Reverted Cleanly)

**Base trunk:** `000cbe6` (`feature/foundry-workflows-trunk`).
**Status:** Track A completed on `enterpriserag` (`val100`) and `graphrag-medical` (`train`) before `orch-optim`'s Claude Code OAuth token expired (`authentication_failed`) mid-`frames`. The empirical results cleanly falsified the frontier-writer hypothesis, so uncommitted Track A scratch edits and temporary cassettes were reverted cleanly with zero dead code left on trunk.

---

## Track A Empirical Results (Disjoint Non-Gate-1 Splits, Identical Frozen Retrieval)

| Suite / Split | Writer Tier | n | Primary Mean | Cost / Q | Delta vs `luna` | vs Baseline A Cost | Grounding |
|---|---|---:|---:|---:|---:|---:|---:|
| **`enterpriserag` `val100`** | `gpt-6-luna` (current) | 100 | **0.6894** | **777 µ$** | baseline | **-53.8%** (`1,684 µ$`) | **1.000** (`0` vetoes) |
| **`enterpriserag` `val100`** | `gpt-6.1-terra(low)` | 100 | `0.6895` | `4,642 µ$` | `+0.02 pp [-3.59, +3.74]` (`p=0.509`, Yellow) | **+175.7% (2.76× MORE expensive)** | `1.000` (`0` vetoes) |
| **`graphrag-medical` `train`** | `gpt-6-luna` (current) | 40 | **0.5432** | **767 µ$** | baseline | **-64.8%** (`2,181 µ$`) | **1.000** (`0` vetoes) |
| **`graphrag-medical` `train`** | `gpt-6.1-terra(low)` | 40 | `0.5537` | `5,426 µ$` | `+1.05 pp [-2.05, +4.45]` (`p=0.735`, Yellow) | **+148.8% (2.49× MORE expensive)** | `1.000` (`0` vetoes) |

---

## Conclusion

1. **Frontier writer upgrade falsified for Gate 1:** On long retrieved dossiers, upgrading the single `VerifiedSynthesizer` writer from `gpt-6-luna` to `gpt-6.1-terra(low)` increased total workflow cost **6.0×–7.1×** (`2.5×–2.8×` *above* Monolithic Baseline A!) while adding only `+0.02 pp` (`enterpriserag`) to `+1.05 pp` (`graphrag-medical`), both statistically indistinguishable from zero.
2. **Existing `gpt-6-luna` Structured DAG is already the Pareto optimum:** It maintains **`1.000` grounding (`0` vetoes)** and matches/edges Monolithic Baseline A (`+1.19 pp` pooled across `n=183`) while delivering **`-65.4%` cost**, **`-38.6%` wall p50**, **`-44.2%` wall p95**, **`-55.9%` model p50**, and **`-73.6%` model p95**.
3. **Cleanliness:** All uncommitted `workflows/` edits, temporary `w12_screen_*.json` results, and `w12_screen.*` cassettes were removed by explicit literal path; trunk remains clean at **623/623 tests green**, **`errors == []`**, **4/5 Vision Gates `PASS`**, **`0 HIGH / 0 MED / 0 LOW`** audit findings, and **`150 MB`** cassettes.
