# orch-engine — Wave 31 Completion Note (final 3 LOW nits)

Branch `feature/workflows-engine`, base `5b827cc`. All 3 LOW nits are closed.

| # | Fix | Test |
| --- | --- | --- |
| 1a | `ImagePart.media_type` must be `image/<subtype>` (`operad/core/llm.py`, in the existing model validator). It is not a `Field(pattern=)`, because a pattern changes the JSON schema and so the digest of any spec whose input embeds `ImagePart`. I checked: `a88d251b…` before and after. | `text/html`, `image/`, `application/json` and a header-injection value are rejected; `image/svg+xml` passes |
| 1b | `_public_https` also rejects SIIT IPv4-translated literals: `::ffff:0:0:0/96` (RFC 2765), next to NAT64 `64:ff9b::/96`. **The brief's `::ffff:0:0/96` is the IPv4-mapped range**, which `ipv4_mapped` already covers, so it would not have rejected `[::ffff:0:127.0.0.1]`. | `https://[::ffff:0:127.0.0.1]/x` is rejected |
| 2 | `check_host` (`operad/core/config.py`) requires an `http` / `https` scheme and no userinfo before it matches the gateway or `OPERAD_ALLOWED_GATEWAY_HOSTS` | `file://`, `ftp://` and `http://user:pass@` on an allowlisted name are rejected |
| 3 | `operad/README.md`: Base64 row `data:image/<subtype>;base64,<data>`; `WorkflowStore` row `spawn(coro, *, name=None)` (a run: `name=run_id`); the `ImagePart` fields row names the `media_type` rule. The brief's lines 86 / 547 had moved to 63 / 647. | — |

**Exit gate:**
- **Tests:** `tests/` + `apps/dashboard/tests` **610**, `apps/uthereal/tests` **13**, `tests/optim` **128**, all passed. `ruff --select F` has 0 findings.
- **Engine LOC** **8,148 ≤ 8,150** (+3). `import operad` is **1.3 ms**.
- **Digests:** unchanged for `VerifiedSynthesizer`, `SearchScreenRead` and an `Agent` with an `ImagePart` input.
- **Cleanup:** `/private/tmp/claude-501/e31` was removed by literal path; `git status` is clean.
