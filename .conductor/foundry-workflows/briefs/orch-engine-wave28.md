# orch-engine — Wave 28 Brief (Adversarial Audit Security Hardening + Erasure Race + Dead-Code & ASD-STE100 Docs Polish)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (`feature/workflows-engine`, fast-forwarded to merged Wave 27 trunk).
**Owned paths:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
**Hard limits:** Engine LOC **`<= 8,150`** (`8,150` now — keep net delta `<= 0` by tightening a few lines!), `import operad <= 5 ms` cumulative, `0` new deps, `0` backwards-compat shims.

---

## Why Wave 28 Exists

An independent read-only **Pre-Final Adversarial Audit** (`73d55a3`) verified zero legacy deps, zero unused imports, zero dead functions, and strong sandbox/tenant isolation — while catching **1 HIGH security hole, 2 MED security/race bugs, 1 LOW dead-code leftover, and 4 minor ASD-STE100 doc drifts**. Wave 28 closes every single one cleanly.

---

## Track A — Security & Race Hardening (1 HIGH + 2 MED)

1. **HIGH — Lock `Configuration.host` SSRF + body reflection (`operad/platform/gateways.py`):**
   - Today, any tenant importing a `WorkflowBundle` via `POST /workflows/v1/import` can set `config.host` to an internal/VPC URL (`http://169.254.169.254`, `http://localhost:18500`), causing server-side HTTP POSTs forwarding `X-Uthereal-*` headers and reflecting up to 500 chars of upstream error bodies in `GatewayError`.
   - **Fix:** In `client_for()` (and validated cleanly when resolving a host), reject any non-`None` `config.host` unless its normalized origin/host matches the configured default `gateway` OR is listed in an explicit `OPERAD_ALLOWED_GATEWAY_HOSTS` env var (comma-separated hosts/origins). Raise `ValueError` (or `BuildError` / `ConfigError` mapped to `400` in `service.py` — check how `service.py` maps errors so invalid hosts fail fast with `400`!).
   - **Tests (`tests/engine/` + `apps/dashboard/tests/test_service.py`):**
     - Arbitrary `config.host="http://169.254.169.254"` rejected with 0 HTTP calls.
     - Matching default gateway host allowed; host listed in `OPERAD_ALLOWED_GATEWAY_HOSTS` allowed.
2. **MED — Harden `_public_https` & `_DATA_URL` in `operad/core/llm.py`:**
   - Verified bypasses today: `https://127.1/x`, `https://0177.0.0.1/x`, `https://0x7f.0.0.1/x`, `https://169.254.43518/latest`, `https://[64:ff9b::127.0.0.1]/x`, `https://metadata.google.internal/x`, and `data:text/html;base64,...`.
   - **Fix:**
     - In `_public_https`: reject IP literals in NAT64 `ip_network("64:ff9b::/96")`; for non-IP hostnames, require `h.rsplit(".", 1)[-1].isalpha()` (blocks all short/octal/hex/decimal IPv4 forms!) and reject `.local` / `.internal` suffixes.
     - Restrict `_DATA_URL` strictly to `data:image/[\w.+-]+(?:;[\w.+-]+=[\w.+-]+)*;base64,(.*)` so non-image MIME types (`data:text/html;base64,...`) are rejected.
   - **Tests (`tests/engine/`):** Verify all 7 bypass payloads above are rejected while valid `https://cdn.example.com/a.png` and `data:image/png;base64,...` pass.
3. **MED — Close queued-run tenant erasure race (`apps/dashboard/operad_dashboard/store.py`):**
   - `erase()` cancels live tasks by `t.get_name() == run_id`, but `execute()` only calls `current_task().set_name(run_id)` after its first event-loop tick — a queued task spawned via `store.spawn(execute)` can escape cancellation and write run files *after* `erase()` completes!
   - **Fix:** Pass `name` at task creation (`def spawn(self, coro, *, name: str | None = None)` → `asyncio.create_task(coro, name=name)`) and pass `name=run_id` when spawning run execution in `service.py` / `store.py`.
   - **Test (`apps/dashboard/tests/test_service.py` or `test_store_contract.py`):** Spawn a queued run, call `erase(tenant)` immediately before yielding to the task, yield, and assert the task was cancelled and zero run files remain on disk!

## Track B — Dead-Code Removal & Engine LOC Diet (`<= 8,150`)

- Delete the leftover `_WARM as _WARM` compat re-export in `operad/core/operators.py:23` (already unused by `operad/eval/evaluate.py`, which calls `prime_once` directly). Update `tests/engine/test_runtime.py:334` to import `_WARM` from `operad.runtime.context`.
- Keep total Engine LOC **`<= 8,150`** (currently `8,150` — trim small redundant lines where safe so the Wave 28 security fixes keep Engine `<= 8,150`!).

## Track C — ASD-STE100 Documentation Polish (4 Audited Drift Spots)

1. **`.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`:**
   - L4 header: update scope to cover Waves 1–28 (`test_store_contract.py`, erasures, `OPERAD_ALLOWED_GATEWAY_HOSTS`).
   - L94: update `OPERAD_KNOWLEDGE_SLOTS` default `4` → `8` and remove `(Wave 22, in progress)`. Add `OPERAD_ALLOWED_GATEWAY_HOSTS`.
   - L113 ("Cortex codegen"): add `workflows_erasures_create` and `workflows_erasures_get` so all 11 operations are listed.
2. **`apps/dashboard/README.md`:**
   - L140–150 `/workflows/v1` route table: add rows for `POST /workflows/v1/erasures` (`workflows_erasures_create`) and `GET /workflows/v1/erasures/{erasure_id}` (`workflows_erasures_get`).
3. **`README.md`:**
   - L72 Concepts table: note that the 9 pattern names live in `operad.agents` (while `ConfidenceCascade` is also in top-level `operad`).
   - L97–113 Env table: add missing key runtime env vars (`FOUNDRY_URL`, `FOUNDRY_TOKEN`, `OPERAD_KNOWLEDGE_SLOTS`, `OPERAD_ALLOWED_GATEWAY_HOSTS`, `OPERAD_MAX_RUNS`, `OPERAD_OTLP_AUTO_EXPORT`, `OTEL_EXPORTER_OTLP_*`, `OPERAD_STUDIO_HOSTS`) or link concisely to `operad/README.md` & `apps/dashboard/README.md`.
4. **`operad/README.md`:**
   - L55: split the 44-word run-on sentence into two crisp ASD-STE100 sentences (≤ 25 words each).
   - L326: note `OfficeNode` is exported from top-level `operad` alongside `PredictNode`/`SolveNode`.
   - Document `OPERAD_ALLOWED_GATEWAY_HOSTS` in the config/env table.

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` + `import operad` cumulative **`<= 5 ms`**.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `operad openapi` valid OpenAPI 3.1.0, byte-identical across 2 runs.
5. Engine LOC **`<= 8,150`**, clean `git status`, throwaway files removed by literal path.
6. Write report to `.conductor/foundry-workflows/reports/orch-engine-wave28.md` and commit all changes on `feature/workflows-engine`.
