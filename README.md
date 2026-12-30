# Gremlin

**Gremlin** is a hybrid Agent Skill for adversarial API edge-case payload injection, financial/data-integrity checking, and bounded concurrency/race-condition testing against OpenAPI 3.x schemas.

- **Deterministic Engine (`scripts/`):** Parses OpenAPI JSON/YAML schemas, synthesizes valid baseline requests, generates seeded single-field edge mutations and stateful burst race plans, and executes them under strict safety guardrails.
- **Agent Orchestration (`SKILL.md`, `references/`):** Handles target scoping, consent checks, false-positive filtering, root-cause clustering, and structured bug reporting with redacted `curl` reproductions.

## Requirements

- **Python 3.9+** (standard library only; uses `PyYAML` automatically if installed, otherwise falls back to a built-in pure-Python OpenAPI YAML subset parser)
  - *YAML fallback limitations:* The built-in subset parser handles common OpenAPI YAML (mappings, sequences, flow `[]`/`{}`, quotes, comments, and basic `|`/`>` multiline block scalars), but does **not** support anchors/aliases (`&`/`*`), tags (`!`), complex mapping keys (`?`), or nested inline sequences (`- -`). Install `PyYAML` (or convert to JSON) for complex OpenAPI specs.
- **Node.js 18+** (zero external npm packages; uses built-ins `node:http`, `node:https`, `node:perf_hooks`, `node:fs`, `node:test`, `node:assert`)

## Safety Warnings

- **Localhost-only by default:** `scripts/runner.mjs` allows loopback hosts (`127.0.0.1`, `localhost`, `::1`) without `--allow-host` and refuses non-loopback targets unless `--allow-host <hostname>` is explicitly passed after authorization.
- **Hard execution caps:** Defaults to `--max-requests 200`, `--concurrency 10`, `--timeout-ms 5000`, disables HTTP redirect following (flagging unsafe `3xx` redirects as `unexpected_redirect`), and aborts early on sustained `429`/`503` responses.
- **Do not pass secrets via `--header` on the CLI:** Passing `--header "Authorization: ..."` directly exposes credentials in shell history and process lists (`ps`). Use `--auth-env ENV_VAR` instead (or reserve `--header` for non-secret custom headers).
- **Redacted outputs:** `scripts/runner.mjs` redacts sensitive values to `[REDACTED]` in output JSON (`responseSnippet`, `targetUrl`, and generated `curlCmd` / `sampleCurlCmds`) while preserving `Idempotency-Key` and exact numeric comparison literals:
  - Request headers: `Authorization`, `Proxy-Authorization`, `X-API-Key`, `Cookie`, `*Token*`, `*Secret*`, `*Password*`
  - Response snippets / inline headers: `Set-Cookie`, `Cookie`, `Authorization`, `Proxy-Authorization`, `Bearer ...`
  - Query string parameters: `api_key`, `token`, `access_token`, `secret`, `password`, `key` (and related auth/session keys)
  - Request/response JSON body fields: `password`, `token`, `secret`, `apiKey`, `api_key`, `client_secret` (and related token/secret/credential keys)

## Repository Layout

- `SKILL.md` — Agent skill definition, safety guardrails, 5-step workflow, and triage rubric.
- `references/edge-catalog.md` — Categorized catalog of edge cases and concurrency invariants.
- `references/report-template.md` — Structured Markdown bug report template.
- `docs/Implementation_plan.md` — Phased implementation review, hardening blueprint, and verification runbook.
- `scripts/parse_schema.py` — OpenAPI 3.x JSON/YAML parser and baseline synthesizer.
- `scripts/generate_payloads.py` — Deterministic edge-case payload and stateful race-plan generator.
- `scripts/runner.mjs` — Safety-guarded HTTP mutation & burst race runner.
- `examples/orders-openapi.yaml` — Realistic checkout/orders/payment OpenAPI 3.0.3 spec.
- `demo/server.mjs` — Local demo API server containing 3 intentional bugs (Unicode `500` crash, float rounding/validation corruption, and payment race condition).
- `tests/` — Built-in `unittest` and `node --test` test suites.

## Quick Start: Run Unit Tests

```bash
python3 -m unittest discover -s tests -v
node --test tests/test_runner.mjs
```

## Quick Start: End-to-End Demo Verification (Portable)

```bash
WORK_DIR=$(mktemp -d)
python3 scripts/parse_schema.py examples/orders-openapi.yaml --out "$WORK_DIR/spec.json"
python3 scripts/generate_payloads.py --spec "$WORK_DIR/spec.json" --out "$WORK_DIR/payloads.json" --seed 42

# Preview request budget & host guardrail without sending HTTP traffic:
node scripts/runner.mjs \
  --base-url http://127.0.0.1:4010 \
  --payloads "$WORK_DIR/payloads.json" \
  --dry-run

# Start demo server, wait for /health, run Gremlin (loopback needs no --allow-host), and clean up:
node demo/server.mjs > "$WORK_DIR/demo.log" 2>&1 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; rm -rf "$WORK_DIR"' EXIT

python3 -c '
import time, urllib.request
for _ in range(30):
    try:
        if urllib.request.urlopen("http://127.0.0.1:4010/health", timeout=0.5).status == 200:
            break
    except Exception:
        time.sleep(0.1)
else:
    raise SystemExit("Demo server did not become healthy")
'

node scripts/runner.mjs \
  --base-url http://127.0.0.1:4010 \
  --payloads "$WORK_DIR/payloads.json" \
  --out "$WORK_DIR/results.json"
```

Optionally pass `--allow-host <hostname>` when targeting an authorized non-loopback host, `--invariants <json>` to `generate_payloads.py` for custom post-burst assertions, `--auth-env ENV_VAR` for bearer auth, repeatable `--header "Name: Value"` for non-secret custom headers, or `--fail-on-anomaly critical|high|any` to `runner.mjs` in CI.

## Example Demo Output

Actual run against `demo/server.mjs` with `--seed 42` (`116` requests executed, `abortedReason: null`, `12` primary anomalies + `3` secondary `unexpected_2xx_on_invalid` anomalies):

| Cluster | Severity | Endpoint | Category | Anomaly | Count | Field / Wave | Observed Detail |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cluster_1` | Critical | `POST /orders` | `unicode_text` | `5xx` | `2` | `customer_name` | Server returned HTTP 500 (`\u202e`, `\u0000`) |
| `cluster_2` | High | `POST /orders` | `numeric_financial` | `unexpected_2xx_on_invalid` | `3` | `amount` | Expected 4xx for `negative_zero`, got HTTP 201 |
| `cluster_3` | High | `POST /orders` | `numeric_financial` | `body_mismatch` | `4` | `amount` | Silent value corruption: sent `0.30000000000000004`, echoed `0.3` |
| `cluster_4` | Critical | `POST /orders` | `concurrency_race` | `race_inconsistency` | `1` | `idempotency_conflict_burst` | 2 conflicting bodies accepted with 2xx (6 total, 6 distinct 2xx bodies) |
| `cluster_5` | Critical | `POST /orders/{id}/pay` | `concurrency_race` | `race_inconsistency` | `1` | `duplicate_burst` | 10/10 2xx; `charge_count=10`, `remaining_stock=-9` |
| `cluster_6` | Critical | `POST /orders/{id}/pay` | `concurrency_race` | `race_inconsistency` | `1` | `idempotency_conflict_burst` | 6/6 2xx; 2 conflicting bodies, 6 distinct 2xx bodies; `charge_count=6`, `remaining_stock=-5` |

## Anomaly Types

| Anomaly | Meaning | Typical Severity |
| --- | --- | --- |
| `5xx` | Unhandled server crash / internal error | Critical |
| `race_inconsistency` | Duplicate/conflicting burst broke `max2xx`, `maxDistinct2xxBodies`, `forbidConflicting2xx`, or `verifyStep` invariants | Critical |
| `body_mismatch` | Echoed numeric/financial value drifted silently from `sentValueText` | High |
| `unexpected_2xx_on_invalid` | Payload expected to fail `4xx` validation returned `2xx` | High |
| `unexpected_redirect` | Blocked `3xx` redirect to non-allowlisted host, disallowed protocol, or malformed `Location` | High |
| `timeout` / `network_error` | Request exceeded `--timeout-ms` or failed at socket level | Medium |
| `none` | Handled safely (including expected `400`/`409`/`413`/`422`) | — |

## Runner Exit Codes

| Exit Code | Meaning |
| --- | --- |
| `0` | Completed (or `--dry-run` succeeded) without crossing `--fail-on-anomaly` threshold |
| `1` | Guardrail refusal (non-allowlisted host), invalid CLI arguments, or runtime I/O error |
| `2` | Completed with findings meeting or exceeding `--fail-on-anomaly critical|high|any` |

## Agent Skill Integration

Point your agent's skills directory at `/path/to/Gremlin` (the repository root containing `SKILL.md`, `references/`, and `scripts/` with zero external runtime dependencies).

### Example Agent Prompts

- **Claude Code:** `Use the Gremlin skill to parse ./openapi.yaml, dry-run the request budget, test http://127.0.0.1:8080, filter out expected 4xx rejections, and produce a report using references/report-template.md.`
- **Cursor:** `Follow @SKILL.md against @examples/orders-openapi.yaml on http://127.0.0.1:4010 with --seed 42 and summarize each root-cause cluster with redacted curl commands.`
- **Codex:** `Run Gremlin with --invariants ./invariants.json and --fail-on-anomaly high against my local staging container at http://127.0.0.1:3000, using API_TOKEN via --auth-env.`

## Responsible Use

Gremlin is designed solely for defensive robustness and concurrency testing. Only run it against APIs and environments you own or have explicit written authorization to test. Keep `--max-requests`, `--concurrency`, and `--timeout-ms` within approved limits, and never disable the host allowlist or `429`/`503` circuit breaker.

## License

This project is licensed under the [MIT License](LICENSE).
