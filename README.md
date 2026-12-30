# Gremlin

**Gremlin** is a hybrid Agent Skill for adversarial API edge-case payload injection, financial/data-integrity checking, and bounded concurrency/race-condition testing against OpenAPI 3.x schemas.

- **Deterministic Engine (`scripts/`):** Parses OpenAPI JSON/YAML schemas, synthesizes valid baseline requests, generates seeded single-field edge mutations and stateful burst race plans, and executes them under strict safety guardrails.
- **Agent Orchestration (`SKILL.md`, `references/`):** Handles target scoping, consent checks, false-positive filtering, root-cause clustering, and structured bug reporting with redacted `curl` reproductions.

## Requirements

- **Python 3.9+** (standard library only; uses `PyYAML` automatically if installed, otherwise falls back to a built-in pure-Python OpenAPI YAML subset parser)
- **Node.js 18+** (zero external npm packages; uses built-ins `node:http`, `node:https`, `node:perf_hooks`, `node:fs`, `node:test`, `node:assert`)

## Safety Warnings

- **Localhost-only by default:** `scripts/runner.mjs` refuses non-loopback targets unless `--allow-host <hostname>` is explicitly passed after authorization.
- **Hard execution caps:** Defaults to `--max-requests 200`, `--concurrency 10`, `--timeout-ms 5000`, disables HTTP redirect following, and aborts early on sustained `429`/`503` responses.
- **Redacted outputs:** Sensitive headers (`Authorization`, `X-API-Key`, `Cookie`, `*Token*`, `*Secret*`) are redacted in output JSON and `curlCmd` snippets. Use `--auth-env ENV_VAR` instead of hardcoding secrets.

## Repository Layout

- `SKILL.md` — Agent skill definition, safety guardrails, workflow, and triage rubric.
- `references/edge-catalog.md` — Categorized catalog of edge cases and concurrency invariants.
- `references/report-template.md` — Structured Markdown bug report template.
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
node scripts/runner.mjs --base-url http://127.0.0.1:4010 --payloads "$WORK_DIR/payloads.json" --dry-run

# Start demo server, wait for /health, run Gremlin, and clean up:
node demo/server.mjs > "$WORK_DIR/demo.log" 2>&1 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; rm -rf "$WORK_DIR"' EXIT
python3 -c 'import time, urllib.request
for _ in range(30):
    try:
        if urllib.request.urlopen("http://127.0.0.1:4010/health", timeout=0.5).status == 200: break
    except Exception: time.sleep(0.1)
else: raise SystemExit("Demo server did not become healthy")'

node scripts/runner.mjs \
  --base-url http://127.0.0.1:4010 \
  --payloads "$WORK_DIR/payloads.json" \
  --out "$WORK_DIR/results.json" \
  --allow-host 127.0.0.1
```

Optionally pass `--invariants <json>` to `generate_payloads.py` for custom post-burst assertions, repeatable `--header "Name: Value"` / `--auth-env ENV_VAR` for authenticated targets (sensitive headers are auto-redacted), or `--fail-on-anomaly critical|high|any` to `runner.mjs` in CI.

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

Point your agent's skills directory at `/Users/bic-sarawut/Project/Gremlin` (the folder contains `SKILL.md`, `references/`, and `scripts/` with zero external runtime dependencies).
