# Gremlin API Robustness & Concurrency Report

## 1. Executive Summary
- **Target API:** `<API Title / Version>` (`<Base URL>`)
- **Overall Risk Assessment:** `<Critical / High / Medium / Low>`
- **Total Requests Executed:** `<totalRequestsExecuted>` (`<casesTotal>` single-field mutations, `<racePlansTotal>` concurrency burst waves)
- **Unique Root-Cause Clusters Detected:** `<count>`
- **Key Takeaway:** `<1-3 sentence summary of critical crashes, silent financial corruption, or race conditions discovered>`

## 2. Guardrails & Scope Used
| Setting | Value | Notes |
| --- | --- | --- |
| Schema Source | `<schema_path>` | Parser: `<pyyaml | yaml_subset_fallback | json>` |
| Target Base URL | `<base_url>` | Loopback / `--allow-host` verified |
| Deterministic Seed | `<seed>` | Reproducible via `generate_payloads.py --seed <seed>` |
| Max Requests Cap | `<maxRequests>` | Executed: `<totalRequestsExecuted>` |
| Concurrency Cap | `<concurrency>` | Timeout: `<timeoutMs> ms` |
| Early Abort Status | `<none | abortedReason>` | Circuit breaker on sustained `429`/`503` |

## 3. Findings Summary Table

| Cluster ID | Severity | Endpoint | Category | Anomaly Type | Count | Affected Fields / Wave | Summary |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cluster_1` | Critical | `POST /orders` | `unicode_text` | `5xx` | `2` | `customer_name` | `<Example: 500 crash on \u202e / \u0000>` |
| `cluster_2` | High | `POST /orders` | `numeric_financial` | `body_mismatch` | `4` | `amount` | `<Example: Silent float rounding/truncation>` |
| `cluster_3` | Critical | `POST /orders/{id}/pay` | `concurrency_race` | `race_inconsistency` | `1` | `duplicate_burst` | `<Example: Double-charge & negative stock>` |

## 4. Root-Cause Clusters

### `<clusterId>` — `<METHOD> <PATH>` (`<anomaly>`, `<severity>`)
- **Affected Fields / Test Cases:** `<affectedFields / labels>`
- **Observed Behavior:** `<HTTP status, response snippet, or verifyStep invariant failure>`
- **Expected Behavior:** `<Proper 400/422 validation rejection, exact numeric preservation, or atomic state lock>`
- **Impact:** `<Business/security impact>`
- **Recommended Fix:** `<Concrete code-level remediation>`

#### Minimal `curl` Reproduction(s) (Sensitive Headers Redacted)
```bash
<paste sampleCurlCmd from results.json, or all entries from sampleCurlCmds for idempotency_conflict_burst>
```

- **Secondary Anomalies / Race Metadata:** `<include secondaryAnomalies, distinct2xxBodyCount, and truncatedByBudget when relevant>`

## 5. False Positives & Healthy Rejections Observed
- List notable edge cases that returned `400`/`413`/`422`/`409` (`anomaly: "none"`) and confirm why no defect was filed (e.g., `2026-02-29` rejected with `400`, `100k` string rejected with `413`).
