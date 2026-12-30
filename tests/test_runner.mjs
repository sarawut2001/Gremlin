import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";
import { createDemoServer } from "../demo/server.mjs";
import {
  buildCurlCmd,
  canonicalizeJsonText,
  estimateRequestCount,
  extractJsonFieldToken,
  isLoopbackHost,
  redactHeaders,
  runGremlin,
  shouldFailOnAnomaly,
  validateTargetUrl,
} from "../scripts/runner.mjs";

test("host allowlist defaults to loopback and rejects non-local without --allow-host", () => {
  assert.equal(isLoopbackHost("127.0.0.1"), true);
  assert.equal(isLoopbackHost("localhost"), true);
  assert.equal(isLoopbackHost("[::1]"), true);
  assert.equal(isLoopbackHost("api.example.com"), false);

  assert.doesNotThrow(() => validateTargetUrl("http://127.0.0.1:4010"));
  assert.doesNotThrow(() => validateTargetUrl("http://localhost:4010"));
  assert.throws(
    () => validateTargetUrl("https://staging.example.com"),
    /Refusing non-local target host/
  );
  assert.doesNotThrow(() =>
    validateTargetUrl("https://staging.example.com", ["staging.example.com"])
  );
  assert.throws(() => validateTargetUrl("file:///etc/passwd"), /Unsupported protocol/);
});

test("sensitive headers are redacted while Idempotency-Key is preserved, and curl truncates giant payloads", () => {
  const redacted = redactHeaders({
    Authorization: "Bearer secret-123",
    "X-API-Key": "key-xyz",
    Cookie: "session=abc",
    "Idempotency-Key": "idem-001",
    "Content-Type": "application/json",
  });
  assert.equal(redacted.Authorization, "[REDACTED]");
  assert.equal(redacted["X-API-Key"], "[REDACTED]");
  assert.equal(redacted.Cookie, "[REDACTED]");
  assert.equal(redacted["Idempotency-Key"], "idem-001");

  const huge = JSON.stringify({ customer_name: "A".repeat(1000) });
  const curlHuge = buildCurlCmd({
    method: "POST",
    url: "http://127.0.0.1:4010/orders",
    headers: { Authorization: "Bearer secret-123", "Idempotency-Key": "idem-001" },
    bodyText: huge,
  });
  assert.match(curlHuge, /Authorization: \[REDACTED\]/);
  assert.match(curlHuge, /Idempotency-Key: idem-001/);
  assert.match(curlHuge, /truncated \d+ bytes total/);

  const curlUnicode = buildCurlCmd({
    method: "POST",
    url: "http://127.0.0.1:4010/orders",
    headers: {},
    bodyText: '{"customer_name":"Alice\u0000\u202eMorgan"}',
  });
  assert.match(curlUnicode, /\\u0000\\u202e/);
});

test("extractJsonFieldToken preserves raw integers beyond MAX_SAFE_INTEGER", () => {
  const token = extractJsonFieldToken('{"id":"ord_1","amount":9007199254740992}', "amount");
  assert.equal(token.found, true);
  assert.equal(token.rawToken, "9007199254740992");
});

test("circuit breaker aborts early on consecutive 429/503 responses", async () => {
  const throttleServer = http.createServer((req, res) => {
    res.writeHead(429, { "Content-Type": "application/json" });
    res.end('{"error":"rate_limited"}');
  });
  await new Promise((resolve) => throttleServer.listen(0, "127.0.0.1", resolve));
  const { port } = throttleServer.address();

  try {
    const cases = Array.from({ length: 20 }, (_, i) => ({
      id: `case_${i}`,
      method: "GET",
      path: "/health",
      category: "test",
      label: `t_${i}`,
      targetField: "",
      pathParams: {},
      queryParams: {},
      headers: {},
      body: null,
      rawBody: null,
      expectation: { expectedOutcome: "accept_or_reject_safely" },
    }));

    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: { seed: 42, baselines: [], cases, race_plans: [] },
      maxRequests: 50,
      concurrency: 1,
      timeoutMs: 2000,
    });
    assert.equal(result.metadata.abortedReason, "circuit_breaker_consecutive_429_503");
    assert.equal(result.metadata.totalRequestsExecuted, 5);
  } finally {
    await new Promise((resolve) => throttleServer.close(resolve));
  }
});

test("runner detects demo server bugs cleanly including secondaryAnomalies", async () => {
  const server = createDemoServer();
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();

  try {
    const payloads = {
      seed: 42,
      baselines: [
        {
          id: "base_health",
          method: "GET",
          path: "/health",
          pathParams: {},
          queryParams: {},
          headers: {},
          body: null,
        },
      ],
      cases: [
        {
          id: "c_unicode",
          method: "POST",
          path: "/orders",
          category: "unicode_text",
          label: "rtl_override",
          targetField: "customer_name",
          pathParams: {},
          queryParams: {},
          headers: {},
          body: { customer_name: "Alice\u202eMorgan", amount: 49.95, currency: "USD" },
          rawBody: null,
          expectation: { expectedOutcome: "accept_or_reject_safely" },
        },
        {
          id: "c_float_round",
          method: "POST",
          path: "/orders",
          category: "numeric_financial",
          label: "half_cent_rounding_10_005",
          targetField: "amount",
          pathParams: {},
          queryParams: {},
          headers: {},
          body: { customer_name: "Alice Morgan", amount: 10.005, currency: "USD" },
          rawBody: '{"customer_name":"Alice Morgan","amount":10.005,"currency":"USD"}',
          expectation: {
            expectedOutcome: "reject_4xx",
            targetFieldPath: "amount",
            sentValue: 10.005,
            sentValueText: "10.005",
            checkEchoExact: true,
          },
        },
        {
          id: "c_neg",
          method: "POST",
          path: "/orders",
          category: "numeric_financial",
          label: "negative_one",
          targetField: "amount",
          pathParams: {},
          queryParams: {},
          headers: {},
          body: { customer_name: "Alice Morgan", amount: -1, currency: "USD" },
          rawBody: null,
          expectation: {
            expectedOutcome: "reject_4xx",
            targetFieldPath: "amount",
            sentValue: -1,
            sentValueText: "-1",
            checkEchoExact: false,
          },
        },
      ],
      race_plans: [
        {
          id: "race_pay",
          type: "duplicate_burst",
          method: "POST",
          path: "/orders/{id}/pay",
          pathTemplate: "/orders/${orderId}/pay",
          pathParams: {},
          queryParams: {},
          setupSteps: [
            {
              method: "POST",
              path: "/orders",
              headers: {},
              body: { customer_name: "Race Tester", amount: 49.95, currency: "USD" },
              extract: { orderId: "id" },
            },
          ],
          verifyStep: {
            method: "GET",
            pathTemplate: "/orders/${orderId}",
            invariants: [
              { field: "charge_count", op: "<=", value: 1 },
              { field: "remaining_stock", op: ">=", value: 0 },
            ],
          },
          concurrency: 5,
          requests: Array.from({ length: 5 }, () => ({
            headers: {},
            body: { payment_method: "card", amount: 49.95, currency: "USD" },
          })),
          invariant: { max2xx: 1, forbid5xx: true },
        },
      ],
    };

    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads,
      maxRequests: 50,
      concurrency: 5,
      timeoutMs: 3000,
    });

    assert.equal(result.cases[0].anomaly, "5xx");
    assert.equal(result.cases[1].anomaly, "body_mismatch");
    assert.deepEqual(
      result.cases[1].secondaryAnomalies.map((a) => a.anomaly),
      ["unexpected_2xx_on_invalid"]
    );
    assert.equal(result.summary.secondaryAnomalyCounts.unexpected_2xx_on_invalid, 1);
    assert.equal(result.cases[2].anomaly, "unexpected_2xx_on_invalid");
    assert.equal(result.raceResults[0].anomaly, "race_inconsistency");
    assert.equal(result.raceResults[0].truncatedByBudget, false);
    assert.ok(result.raceResults[0].twoXxCount > 1);
    assert.ok(result.raceResults[0].verifyFailures.length >= 1);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("runner enforces exact maxRequests cap and aborts with max_requests_reached", async () => {
  let receivedCount = 0;
  const countServer = http.createServer((req, res) => {
    receivedCount += 1;
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end('{"id":"ord_1","status":"ok"}');
  });
  await new Promise((resolve) => countServer.listen(0, "127.0.0.1", resolve));
  const { port } = countServer.address();

  try {
    const cases = Array.from({ length: 10 }, (_, i) => ({
      id: `cap_${i}`,
      method: "GET",
      path: "/health",
      category: "test",
      label: `c_${i}`,
      targetField: "",
      pathParams: {},
      queryParams: {},
      headers: {},
      body: null,
      rawBody: null,
      expectation: { expectedOutcome: "accept_or_reject_safely" },
    }));

    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: {
        seed: 42,
        baselines: [
          { id: "b1", method: "GET", path: "/health", pathParams: {}, queryParams: {}, headers: {}, body: null },
        ],
        cases,
        race_plans: [
          {
            id: "r1",
            type: "duplicate_burst",
            method: "POST",
            path: "/orders",
            pathTemplate: "/orders",
            pathParams: {},
            queryParams: {},
            setupSteps: [],
            verifyStep: null,
            concurrency: 3,
            requests: Array.from({ length: 3 }, () => ({ headers: {}, body: { a: 1 } })),
            invariant: { max2xx: 1 },
          },
        ],
      },
      maxRequests: 3,
      concurrency: 1,
      timeoutMs: 2000,
    });

    assert.equal(result.metadata.totalRequestsExecuted, 3);
    assert.equal(receivedCount, 3);
    assert.equal(result.metadata.abortedReason, "max_requests_reached");
    assert.equal(result.raceResults.length, 0);
  } finally {
    await new Promise((resolve) => countServer.close(resolve));
  }
});

test("runner marks race wave truncatedByBudget when maxRequests expires mid-wave", async () => {
  const srv = http.createServer((req, res) => {
    req.resume();
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end('{"id":"ord_99","status":"paid"}');
    });
  });
  await new Promise((resolve) => srv.listen(0, "127.0.0.1", resolve));
  const { port } = srv.address();

  try {
    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: {
        seed: 42,
        baselines: [],
        cases: [],
        race_plans: [
          {
            id: "r_partial",
            type: "duplicate_burst",
            method: "POST",
            path: "/orders/{id}/pay",
            pathTemplate: "/orders/${resourceId}/pay",
            pathParams: {},
            queryParams: {},
            setupSteps: [
              { method: "POST", path: "/orders", headers: {}, body: { a: 1 }, extract: { resourceId: "id" } },
            ],
            verifyStep: { method: "GET", pathTemplate: "/orders/${resourceId}", invariants: [] },
            concurrency: 5,
            requests: Array.from({ length: 5 }, () => ({ headers: {}, body: { amount: 10 } })),
            invariant: { max2xx: 1 },
          },
        ],
      },
      maxRequests: 4,
      concurrency: 5,
      timeoutMs: 2000,
    });

    assert.equal(result.metadata.totalRequestsExecuted, 4);
    assert.equal(result.metadata.abortedReason, "max_requests_reached");
    assert.equal(result.raceResults.length, 1);
    assert.equal(result.raceResults[0].executedCount, 3);
    assert.equal(result.raceResults[0].truncatedByBudget, true);
  } finally {
    await new Promise((resolve) => srv.close(resolve));
  }
});

test("runner checks maxDistinct2xxBodies with canonical JSON key sorting and captures conflicting sampleCurlCmds", async () => {
  assert.equal(
    canonicalizeJsonText('{"b":2,"a":1}'),
    canonicalizeJsonText('{ "a": 1, "b": 2 }')
  );

  let mode = "same";
  let reqIdx = 0;
  const idemServer = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      reqIdx += 1;
      res.writeHead(201, { "Content-Type": "application/json" });
      if (mode === "same") {
        // Semantically identical JSON with alternating key order -> must count as 1 distinct body
        res.end(reqIdx % 2 === 0 ? '{"id":"ord_1","amount":49.95}' : '{"amount":49.95,"id":"ord_1"}');
      } else {
        const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
        res.end(JSON.stringify({ id: `ord_${reqIdx}`, amount: body.amount }));
      }
    });
  });
  await new Promise((resolve) => idemServer.listen(0, "127.0.0.1", resolve));
  const { port } = idemServer.address();

  try {
    const plan = {
      id: "idem_wave",
      type: "idempotency_conflict_burst",
      method: "POST",
      path: "/orders",
      pathTemplate: "/orders",
      pathParams: {},
      queryParams: {},
      setupSteps: [],
      verifyStep: null,
      concurrency: 4,
      requests: [
        { headers: { "Idempotency-Key": "k-1" }, body: { amount: 49.95 } },
        { headers: { "Idempotency-Key": "k-1" }, body: { amount: 99.95 } },
        { headers: { "Idempotency-Key": "k-1" }, body: { amount: 49.95 } },
        { headers: { "Idempotency-Key": "k-1" }, body: { amount: 99.95 } },
      ],
      invariant: { max2xx: 4, maxDistinct2xxBodies: 1, forbidConflicting2xx: false },
    };

    const sameRes = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: { seed: 42, baselines: [], cases: [], race_plans: [plan] },
      extraHeaders: { Authorization: "Bearer super-secret" },
      maxRequests: 20,
      concurrency: 4,
      timeoutMs: 2000,
    });
    assert.equal(sameRes.raceResults[0].distinct2xxBodyCount, 1);
    assert.equal(sameRes.raceResults[0].anomaly, "none");

    mode = "distinct";
    const diffRes = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: { seed: 42, baselines: [], cases: [], race_plans: [plan] },
      extraHeaders: { Authorization: "Bearer super-secret" },
      maxRequests: 20,
      concurrency: 4,
      timeoutMs: 2000,
    });
    assert.equal(diffRes.raceResults[0].anomaly, "race_inconsistency");
    assert.equal(diffRes.raceResults[0].distinct2xxBodyCount, 4);
    assert.match(diffRes.raceResults[0].anomalyDetail, /maxDistinct2xxBodies|distinct 2xx response body/);
    assert.equal(diffRes.raceResults[0].sampleCurlCmds.length, 2);
    assert.match(diffRes.raceResults[0].sampleCurlCmds[0], /Authorization: \[REDACTED\]/);
    assert.match(diffRes.raceResults[0].sampleCurlCmds[0], /Idempotency-Key: k-1/);
    const combinedCurls = diffRes.raceResults[0].sampleCurlCmds.join("\n");
    assert.match(combinedCurls, /49\.95/);
    assert.match(combinedCurls, /99\.95/);
  } finally {
    await new Promise((resolve) => idemServer.close(resolve));
  }
});

test("runner flags external 3xx redirect as unexpected_redirect without following", async () => {
  const redirServer = http.createServer((req, res) => {
    res.writeHead(302, { Location: "https://evil.example/cb" });
    res.end();
  });
  await new Promise((resolve) => redirServer.listen(0, "127.0.0.1", resolve));
  const { port } = redirServer.address();

  try {
    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: {
        seed: 42,
        baselines: [],
        cases: [
          {
            id: "redir_1",
            method: "GET",
            path: "/bounce",
            category: "structural_type",
            label: "redirect_check",
            targetField: "",
            pathParams: {},
            queryParams: {},
            headers: {},
            body: null,
            rawBody: null,
            expectation: { expectedOutcome: "accept_or_reject_safely" },
          },
        ],
        race_plans: [],
      },
      maxRequests: 10,
      concurrency: 1,
      timeoutMs: 2000,
    });
    assert.equal(result.cases[0].anomaly, "unexpected_redirect");
    assert.match(result.cases[0].anomalyDetail, /evil\.example/);
  } finally {
    await new Promise((resolve) => redirServer.close(resolve));
  }
});

test("circuit breaker aborts on high 429/503 rate (>50% after 10 requests)", async () => {
  let idx = 0;
  const flakyServer = http.createServer((req, res) => {
    idx += 1;
    // Alternate 503, 503, 200 so consecutiveThrottle never hits 5, yet rate hits 7/10 = 70%.
    const code = idx % 3 === 0 ? 200 : 503;
    res.writeHead(code, { "Content-Type": "application/json" });
    res.end(code === 200 ? '{"ok":true}' : '{"error":"busy"}');
  });
  await new Promise((resolve) => flakyServer.listen(0, "127.0.0.1", resolve));
  const { port } = flakyServer.address();

  try {
    const cases = Array.from({ length: 20 }, (_, i) => ({
      id: `rate_${i}`,
      method: "GET",
      path: "/health",
      category: "test",
      label: `r_${i}`,
      targetField: "",
      pathParams: {},
      queryParams: {},
      headers: {},
      body: null,
      rawBody: null,
      expectation: { expectedOutcome: "accept_or_reject_safely" },
    }));
    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: { seed: 42, baselines: [], cases, race_plans: [] },
      maxRequests: 30,
      concurrency: 1,
      timeoutMs: 2000,
    });
    assert.equal(result.metadata.abortedReason, "circuit_breaker_high_429_503_rate");
    assert.equal(result.metadata.totalRequestsExecuted, 10);
  } finally {
    await new Promise((resolve) => flakyServer.close(resolve));
  }
});

test("clusters separate by category, estimateRequestCount & shouldFailOnAnomaly work, and demo handles bad percent-encoding", async () => {
  const srv = createDemoServer();
  await new Promise((resolve) => srv.listen(0, "127.0.0.1", resolve));
  const { port } = srv.address();

  try {
    const badPctStatus = await new Promise((resolve, reject) => {
      http
        .get(`http://127.0.0.1:${port}/orders/%E0%A4%A`, (res) => {
          res.resume();
          res.on("end", () => resolve(res.statusCode));
        })
        .on("error", reject);
    });
    assert.equal(badPctStatus, 400);

    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: {
        seed: 42,
        baselines: [],
        cases: [
          {
            id: "cat_num",
            method: "POST",
            path: "/orders",
            category: "numeric_financial",
            label: "negative_one",
            targetField: "amount",
            pathParams: {},
            queryParams: {},
            headers: {},
            body: { customer_name: "Alice", amount: -1, currency: "USD" },
            rawBody: null,
            expectation: { expectedOutcome: "reject_4xx" },
          },
          {
            id: "cat_struct",
            method: "POST",
            path: "/orders",
            category: "structural_type",
            label: "custom_invalid",
            targetField: "amount",
            pathParams: {},
            queryParams: {},
            headers: {},
            body: { customer_name: "Bob", amount: -2, currency: "USD" },
            rawBody: null,
            expectation: { expectedOutcome: "reject_4xx" },
          },
        ],
        race_plans: [],
      },
      maxRequests: 10,
      concurrency: 1,
      timeoutMs: 2000,
    });
    assert.equal(result.summary.rootCauseClusters.length, 2);
    assert.deepEqual(
      result.summary.rootCauseClusters.map((c) => c.category).sort(),
      ["numeric_financial", "structural_type"]
    );
    assert.equal(shouldFailOnAnomaly(result.summary, "critical"), false);
    assert.equal(shouldFailOnAnomaly(result.summary, "high"), true);
    assert.equal(shouldFailOnAnomaly(result.summary, "any"), true);

    const est = estimateRequestCount(
      {
        baselines: [{}],
        cases: [{}, {}],
        race_plans: [{ setupSteps: [{}], requests: [{}, {}, {}, {}], verifyStep: {} }],
      },
      3
    );
    assert.deepEqual(est, {
      baselines: 1,
      cases: 2,
      raceSetup: 1,
      raceBurst: 3,
      raceVerify: 1,
      total: 8,
    });
  } finally {
    await new Promise((resolve) => srv.close(resolve));
  }
});

test("runner classifies slow responses exceeding timeoutMs as timeout with medium severity", async () => {
  const slowServer = http.createServer((req, res) => {
    const timer = setTimeout(() => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end('{"status":"ok"}');
    }, 350);
    req.on("close", () => clearTimeout(timer));
  });
  await new Promise((resolve) => slowServer.listen(0, "127.0.0.1", resolve));
  const { port } = slowServer.address();

  try {
    const result = await runGremlin({
      baseUrl: `http://127.0.0.1:${port}`,
      payloads: {
        seed: 42,
        baselines: [],
        cases: [
          {
            id: "slow_1",
            method: "GET",
            path: "/slow",
            category: "structural_type",
            label: "timeout_probe",
            targetField: "",
            pathParams: {},
            queryParams: {},
            headers: {},
            body: null,
            rawBody: null,
            expectation: { expectedOutcome: "accept_or_reject_safely" },
          },
        ],
        race_plans: [],
      },
      maxRequests: 5,
      concurrency: 1,
      timeoutMs: 100,
    });
    assert.equal(result.cases[0].anomaly, "timeout");
    assert.equal(result.summary.rootCauseClusters[0].severity, "medium");
  } finally {
    await new Promise((resolve) => slowServer.close(resolve));
  }
});
