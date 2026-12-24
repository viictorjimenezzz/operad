# orch-engine — Wave 31 Brief (Close Final 3 LOW Pre-Sign-Off Audit Nits — Zero Findings Target)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (`feature/workflows-engine`, fast-forwarded to clean merged trunk).
**Owned paths:** `operad/core/{llm.py,config.py}`, `operad/README.md`, `tests/engine/{test_imagepart.py,test_gateways.py}`.
**Hard limits:** Engine LOC **`<= 8,150`** (`8,145` now — 5 lines headroom!), `import operad <= 5 ms` cumulative, `0` new deps.

---

## Why Wave 31 Exists

The independent **Final Pre-Sign-Off Adversarial Audit** reported **ZERO HIGH, ZERO MED** across all code & docs, and surfaced just **3 tiny LOW nits** in Engine/README. Closing them achieves **0 HIGH / 0 MED / 0 LOW** across the entire repository!

---

## 3 Surgical Fixes (5 Minutes Total)

1. **`operad/core/llm.py` (`ImagePart.media_type` + SIIT `::ffff:0:0/96`):**
   - Validate `media_type` on `ImagePart(data_base64=..., media_type=...)` must match `image/<subtype>` (e.g. reject `media_type="text/html"`), matching `ImagePart.url`'s `data:image/` guard.
   - Add SIIT `ip_network("::ffff:0:0/96")` alongside NAT64 `64:ff9b::/96` in `_public_https` so `https://[::ffff:0:127.0.0.1]/x` is rejected too.
   - Add 2 focused test assertions in `tests/engine/test_imagepart.py`.
2. **`operad/core/config.py` (`check_host` scheme + userinfo guard):**
   - Before checking `OPERAD_ALLOWED_GATEWAY_HOSTS`, require `u.scheme in ("http", "https")` and `"@" not in u.netloc` so `file://gw.example.com/...` and `http://user:pass@gw.example.com` are rejected even when `gw.example.com` is allowlisted as a bare hostname.
   - Add 2 focused test assertions in `tests/engine/test_gateways.py`.
3. **`operad/README.md` (2 W28 leftovers):**
   - Line 86 (`Base64` row): `data:<type>/<subtype>;base64,<data>` → `data:image/<subtype>;base64,<data>`.
   - Line 547 (`WorkflowStore` table): `spawn(coro)` → `spawn(coro, *, name=None)`.

## Exit Gate

1. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
2. `ruff check --select F` = `0` findings.
3. Engine LOC **`<= 8,150`**, `import operad <= 5 ms`, spec digests unchanged, clean `git status`.
4. Write a brief 15-line completion note to `.conductor/foundry-workflows/reports/orch-engine-wave31.md` and commit on `feature/workflows-engine`.
