# 09 — Wave 2 Live Failure Forensics & Wave 3 Hill-Climbing Playbook

> 100% leakage-free synthesis from scorer mechanics (`bench-hub`) + `train` split cassette forensics. Zero `val`/`holdout` entities or answers.

---

## 1. Critical Scorer Discovery — `t2-ragbench` `verified_acc` vs Raw `numerical_accuracy_tol`

- In `bench-hub/scorers/data/t2-ragbench_verified_manifest.json`, **`21 / 26` (`80.8%`)** of `export90`'s `convfinqa_derived` items are officially **`relabeled`** because the upstream ConvFinQA export paired percentage-change questions (`(b - a)/a * 100`) with absolute differences (`b - a`) or wrong-turn intermediates.
- Therefore, any mathematically correct system hits a `~19%` ceiling (`14–29%` on a 7-Q slice) on raw `numerical_accuracy_tol` for `convfinqa_derived`, while scoring **`95.5%`** on official `verified_acc`!
- **Mandatory Protocol Rule:** On `t2-ragbench` `val`/`holdout` (`export90`), track **`verified_acc` as the primary accuracy gate** (and report raw `numerical_accuracy_tol` alongside it as secondary). **NEVER** optimize prompts toward corrupted raw `convfinqa_derived` labels.

---

## 2. Five Leakage-Free Wave 3 Breakthroughs (Targets: +15–20 pp Accuracy, -40% Cost, -50% p50 Latency)

| # | Corpus / Target | Measured Bottleneck (`train` forensics) | Exact General Fix | Expected Impact |
|---|---|---|---|---|
| **F1** | `t2-ragbench` (`T2FinancialWorkflow`) | `TableLookup` (`SQLPlanner -> SafeTabular`) hit **`0 / 23` (`0.0%`)** non-empty rows while burning **`20.2%` of total cost (`111 µ$/q`)** due to overly narrow `line_item ILIKE` filters. | Broaden `SQLPlanner` to `company + fiscal_year LIMIT 40` (no brittle exact-phrase `line_item` filter) OR gate `TableLookup` as a fallback only when text retrieval fails. | **`-20%` cost** (`535 → ~425 µ$/q`) at equal or higher accuracy. |
| **F2** | `t2-ragbench` (`FormulaWriter` + Read) | Missed sibling table on rank-#1 doc (`r1=1`, only read 4 chunks); unsigned decrease (`17 million` vs `-17`) failed scorer because scorer auto-negates percentages, not amounts. | Add 1-hop in-doc expansion on rank-#1 filing when required operands are absent; add general sign rule: *"A stated decrease/decline/loss in an amount is negative unless magnitude is requested."* | Fixes remaining `train` non-artifact failures (`95.5% → 97–100%` `verified_acc`). |
| **F3** | `enterpriserag` (`s1-decision` + `SQLPlanner`) | 3-axis `DecisionBatchScorer` overflowed `64` Qs into 2 calls (`153 µ$/call`) despite `DocumentRead` already fetching authoritative SQL panel status; `_Locate` discarded `>50%` of tabular hits via `len(rows) <= 3` cap. | Collapse `s1-decision` to **1 axis (`relevance`)** (`<=32` Qs, always 1 fast `0.40s` call, `-60%` screen cost); upgrade `_Locate` to filter by enum `item_kind`/`tool`/`status` (`LIMIT 25`) for corpus-wide enumerations and merge IDs without discarding `>3` rows. | **`-100–150 µ$/q`**, `1` call screening, unlocks `completeness`/`project_related` multi-doc recall. |
| **F4** | `enterpriserag` (Multi-Doc Reading + `semantic` Recall) | Hard `READ_DOCS=3` & `1200`-char windows starved 4–9 doc `completeness`/`project_related` items and caused heading-only stubs (`15–30%` `false_abstention`); `EvidencePlanner` parroted question words (`semantic = 0.25`). | Scale `READ_DOCS` adaptively (`2` for single-doc, up to `6–8` for multi-doc approved clusters); raise `window(max_chars=2400)`; update `EvidencePlanner` to emit **1 lexical + 1–2 conceptual/operational synonym queries** (capped at `3` total queries -> `-25%` search calls). | Lifts `semantic` (`0.25 → 0.70+`), `completeness`/`project_related`, cuts `false_abstention` (`20% → <5%`). |
| **F5** | `enterpriserag` (`Synthesizer` KV Cache & Effort) | `Synthesizer` (`gpt-6-luna`) burned **`553 µ$/q` (57% of total cost, `p95=11.6s`)** at default effort with **`0` cached input tokens**! | Audit why `Synthesizer` got `0` cached input tokens (check prefix length `>= 1024` tokens or prompt stability!) and test `reasoning_effort="low"` (or adaptive `low` for `<=3` passages, `medium` for multi-doc synthesis) while keeping `$0` `DraftAuditor` fast-finalize. | **`-40%` synthesis cost**, **`-50%` p95 LLM latency**. |
