---
name: gremlin
description: Hybrid Agent Skill for deterministic adversarial API edge-case payload injection, financial/data-integrity verification, and bounded concurrency/race-condition testing against OpenAPI 3.x schemas.
---

# Gremlin: Adversarial API Robustness & Race Testing

Gremlin pairs deterministic Python/Node scripts (for reproducible payload mutation, exact numeric echo checks, and millisecond-aligned concurrency bursts) with Agent-driven scoping, safety checks, false-positive filtering, and root-cause triage.

## Non-Negotiable Safety Rules

1. **Localhost-Only Default:** Never target non-loopback hosts (`127.0.0.1`, `localhost`, `::1`) without explicit user authorization and an explicit `--allow-host <host>` flag matching the target URL.
2. **Never Bypass Rate Limits or Production Protections:** Keep `--max-requests` (default `200`), `--concurrency` (default `10`), and `--timeout-ms` (default `5000`) within approved bounds. Never disable or bypass the runner's `429`/`503` circuit breaker.
3. **No Redirect Pivoting:** The runner refuses to follow HTTP redirects automatically; external redirect targets are flagged instead of pursued.
4. **No Destructive Exploit Payloads:** Gremlin uses benign boundary markers (`probeTag: "non_exploit_boundary_probe"`) solely to verify input sanitization and error handling—never real exploit chains.
5. **Credential Hygiene:** Always pass secrets via environment variables (`--auth-env ENV_VAR`). Pass non-secret custom headers via repeatable `--header "Name: Value"` (never inline secrets on the CLI). Verify sensitive request headers (`Authorization`, `Proxy-Authorization`, `X-API-Key`, `Cookie`, `*Token*`, `*Secret*`), query parameters (`api_key`, `token`, `access_token`, `secret`, `password`, `key`), JSON body fields (`password`, `token`, `secret`, `apiKey`, `api_key`, `client_secret`), and response snippets (`Set-Cookie` headers and sensitive JSON fields) appear as `[REDACTED]`.

## Deterministic 5-Step Execution Workflow

### Step 1: Scope & Consent Verification
- Confirm the OpenAPI schema path (`*.yaml`, `*.yml`, or `*.json`) and target `--base-url`.
- If the target host is NOT loopback, stop and confirm written authorization before passing `--allow-host`.
- Confirm whether authenticated headers (`--auth-env`) are required.

### Step 2: Parse & Normalize OpenAPI Schema
Run:
```bash
python3 scripts/parse_schema.py <schema_path> --out /tmp/gremlin-spec.json
```
Verify that endpoints, semantic tags (`financial`, `temporal`, `email`, `text`, `quantity`, `idempotency_key`), and a `validBaseline` per endpoint were generated.

### Step 3: Generate Deterministic Payloads & Race Plans
Run:
```bash
python3 scripts/generate_payloads.py --spec /tmp/gremlin-spec.json --out /tmp/gremlin-payloads.json --seed 42
```
Optionally pass `--invariants <invariants.json>` to override post-burst `verifyStep` invariants per `"METHOD /path"` endpoint (otherwise Gremlin uses labeled heuristic fallbacks recorded under `invariantSource`). Use `--profile full` only when `--max-requests` has been explicitly raised to cover nested fields and query/header probes exhaustively.

### Step 4: Execute Guarded Test Run
Preview budget and host validation without sending traffic (optional):
```bash
node scripts/runner.mjs \
  --base-url http://127.0.0.1:4010 \
  --payloads /tmp/gremlin-payloads.json \
  --dry-run
```
Then execute (`--allow-host` is optional for loopback hosts `127.0.0.1`, `localhost`, `::1`, and required for non-loopback hosts):
```bash
node scripts/runner.mjs \
  --base-url http://127.0.0.1:4010 \
  --payloads /tmp/gremlin-payloads.json \
  --out /tmp/gremlin-results.json
```
Pass `--fail-on-anomaly critical|high|any` in CI pipelines to return exit code `2` when findings meet or exceed that severity threshold. Check `metadata.abortedReason` in `/tmp/gremlin-results.json` to ensure the run was not prematurely halted by budget or throttling caps.

### Step 5: Filter False Positives & Compile Report
Inspect `summary.rootCauseClusters`, `cases`, and `raceResults` in `/tmp/gremlin-results.json`, apply the triage rules below, and produce a Markdown report matching [references/report-template.md](references/report-template.md). Reference [references/edge-catalog.md](references/edge-catalog.md) when explaining why specific edge inputs matter.

## False-Positive Filtering Rules

1. **Expected `4xx` Rejections (`anomaly: "none"`):**
   - `400 Bad Request`, `413 Payload Too Large`, `422 Unprocessable Entity`, and `409 Conflict` (on state-transition guards or duplicate `Idempotency-Key` conflicts) are **healthy defenses**, not bugs.
2. **State Depletion on Non-Setup Mutation Cases:**
   - If a baseline check transitions a shared seed ID (e.g., `ord_1` becomes `paid`), later single-field mutation tests on `POST /orders/{id}/pay` may return `409 Conflict`. Verify `409` is not reported as an anomaly unless a `5xx` or race inconsistency occurred.
3. **Benign Boundary Probes (`non_exploit_boundary_probe`):**
   - Inputs like `O'Reilly' -- gremlin_probe` or `<b>gremlin_probe</b>` only qualify as defects if the server returns `5xx` (unhandled SQL/parser failure) or renders raw unescaped HTML in an HTML response. A JSON API echoing plain JSON strings with `application/json` is **not** an XSS vulnerability.
4. **Silent Numeric Drift vs Intentional Rounding Policies:**
   - Flag `body_mismatch` on `financial` fields when values like `10.005`, `0.30000000000000004`, or `9007199254740993` are silently mutated in the response without returning a `400`/`422` precision error.
   - Check `secondaryAnomalies` (and `summary.secondaryAnomalyCounts`) when a single case triggers both `body_mismatch` and `unexpected_2xx_on_invalid`.
   - For `idempotency_conflict_burst`, inspect both `distinct2xxBodyCount`, `truncatedByBudget`, and `sampleCurlCmds` (contains up to 2 conflicting redacted `curl` commands).

## Severity Rubric

| Severity | Criteria | Examples |
| --- | --- | --- |
| **Critical** | Unhandled `5xx` crashes, concurrency double-charges, negative stock, or conflicting `2xx` acceptance on the same `Idempotency-Key`. | `500` on `\u202e`/`\u0000`; `10/10` concurrent `/pay` bursts returning `200` with `remaining_stock: -9`. |
| **High** | `unexpected_2xx_on_invalid` on financial/security invariants, silent `body_mismatch` corrupting monetary/integer precision, or `unexpected_redirect` to non-allowlisted hosts/protocols. | Negative `amount: -1` returning `201`; `10.005` silently rounded to `10.01`; `9007199254740993` truncated to `9007199254740992`; `302` to `https://evil.example/cb`. |
| **Medium** | Missing validation on non-financial schema constraints (`2026-02-29`, invalid email, invalid `+25:00` offset) or request timeouts under deep nesting. | Accepting `2026-02-29T10:00:00Z` with `201`. |
| **Low** | Minor error-message leakage (stack traces in `4xx` responses) or inconsistent status codes (`400` vs `422`). | Verbose internal validation paths in `400` detail. |
