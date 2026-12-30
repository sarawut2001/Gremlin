#!/usr/bin/env node
import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { pathToFileURL } from "node:url";

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1"]);
const SENSITIVE_EXACT_HEADERS = new Set([
  "authorization",
  "proxy-authorization",
  "cookie",
  "set-cookie",
  "x-api-key",
  "api-key",
  "x-auth-token",
]);

export function normalizeHostname(hostname) {
  return String(hostname || "")
    .replace(/^\[|\]$/g, "")
    .trim()
    .toLowerCase();
}

export function isLoopbackHost(hostname) {
  return LOOPBACK_HOSTS.has(normalizeHostname(hostname));
}

export function validateTargetUrl(baseUrl, allowHosts = []) {
  let parsed;
  try {
    parsed = new URL(baseUrl);
  } catch {
    throw new Error(`Invalid --base-url: ${baseUrl}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`Unsupported protocol '${parsed.protocol}'. Only http: and https: are allowed.`);
  }
  const host = normalizeHostname(parsed.hostname);
  const allowedSet = new Set(allowHosts.map(normalizeHostname).filter(Boolean));
  if (!isLoopbackHost(host) && !allowedSet.has(host)) {
    throw new Error(
      `Refusing non-local target host '${host}'. Pass --allow-host ${host} after confirming authorization.`
    );
  }
  return parsed;
}

const SENSITIVE_EXACT_QUERY_PARAMS = new Set([
  "api_key",
  "apikey",
  "api-key",
  "token",
  "access_token",
  "refresh_token",
  "auth_token",
  "id_token",
  "secret",
  "client_secret",
  "password",
  "passwd",
  "key",
  "auth",
  "authorization",
  "session",
  "session_id",
  "cookie",
  "signature",
  "sig",
]);

const SENSITIVE_EXACT_BODY_KEYS = new Set([
  "password",
  "passwd",
  "token",
  "access_token",
  "accesstoken",
  "refresh_token",
  "refreshtoken",
  "auth_token",
  "authtoken",
  "id_token",
  "idtoken",
  "secret",
  "client_secret",
  "clientsecret",
  "api_key",
  "apikey",
  "x_api_key",
  "authorization",
  "proxy_authorization",
  "cookie",
  "set_cookie",
  "credential",
  "credentials",
]);

const SENSITIVE_BODY_KEY_HINT_RE =
  /(password|passwd|token|secret|api[-_]?key|authorization|cookie|credential)/i;

export function isSensitiveHeader(name) {
  const lower = String(name || "").trim().toLowerCase();
  if (!lower || lower === "idempotency-key") return false;
  if (SENSITIVE_EXACT_HEADERS.has(lower)) return true;
  return /(token|secret|password|passwd|auth|api[-_]?key|credential|session)/i.test(lower);
}

export function redactHeaders(headers) {
  const out = {};
  for (const [k, v] of Object.entries(headers || {})) {
    out[k] = isSensitiveHeader(k) ? "[REDACTED]" : String(v);
  }
  return out;
}

export function isSensitiveQueryParam(name) {
  const lower = String(name || "").trim().toLowerCase();
  if (!lower || lower === "idempotency_key" || lower === "idempotency-key") return false;
  if (SENSITIVE_EXACT_QUERY_PARAMS.has(lower)) return true;
  return /(token|secret|password|passwd|api[-_]?key|client[-_]?secret|credential|authorization)/i.test(
    lower
  );
}

export function redactUrl(rawUrl) {
  const text = String(rawUrl || "");
  if (!text.includes("?")) return text;
  let parsed;
  try {
    parsed = new URL(text);
  } catch {
    return text.replace(/([?&])([^=&]+)=([^&#]*)/g, (match, sep, key) => {
      let decodedKey = key;
      try {
        decodedKey = decodeURIComponent(key);
      } catch {
        // Keep raw key
      }
      return isSensitiveQueryParam(decodedKey) ? `${sep}${key}=[REDACTED]` : match;
    });
  }
  let changed = false;
  const parts = [];
  for (const [k, v] of parsed.searchParams.entries()) {
    if (isSensitiveQueryParam(k)) {
      changed = true;
      parts.push(`${encodeURIComponent(k)}=[REDACTED]`);
    } else {
      parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(v)}`);
    }
  }
  if (!changed) return text;
  const hash = parsed.hash || "";
  return `${parsed.origin}${parsed.pathname}?${parts.join("&")}${hash}`;
}

export function isSensitiveBodyKey(name) {
  const lower = String(name || "").trim().toLowerCase();
  if (!lower || lower === "idempotency_key" || lower === "idempotency-key" || lower === "idempotencykey") {
    return false;
  }
  const normalized = lower.replace(/-/g, "_");
  if (SENSITIVE_EXACT_BODY_KEYS.has(normalized)) return true;
  return /(password|passwd|client_?secret|api_?key|access_?token|refresh_?token|auth_?token|id_?token|_token$|_secret$|authorization|set_?cookie|credential)/i.test(
    normalized
  );
}

function hasUnsafeOrRawJsonToken(text) {
  return /(?:^|[\s:,\[\{])-0(?:$|[\s,\]\}])|\b\d{16,}\b|\bNaN\b/.test(text);
}

function redactTextHeaderPatterns(text) {
  return String(text)
    .replace(
      /\b(set-cookie|cookie|proxy-authorization|authorization)\s*:\s*[^\r\n"]+/gi,
      "$1: [REDACTED]"
    )
    .replace(/\b(Bearer)\s+[A-Za-z0-9._\-~+\/=]+/gi, "$1 [REDACTED]");
}

function redactSensitiveJsonFieldsFallback(text) {
  // Preserves raw numeric literals (-0, 9007199254740993, NaN) and truncated JSON snippets.
  return text.replace(
    /("(?:\\.|[^"\\])*")\s*:\s*("(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null|"[^"\r\n]*$)/g,
    (match, quotedKey) => {
      let key;
      try {
        key = JSON.parse(quotedKey);
      } catch {
        return match;
      }
      if (!isSensitiveBodyKey(key)) return match;
      return `${quotedKey}:"[REDACTED]"`;
    }
  );
}

export function redactBodyText(bodyText) {
  if (bodyText === null || bodyText === undefined) return bodyText;
  const text = String(bodyText);
  if (!text) return text;

  let out = redactTextHeaderPatterns(text);
  if (!SENSITIVE_BODY_KEY_HINT_RE.test(out)) {
    return out;
  }

  if (!hasUnsafeOrRawJsonToken(out)) {
    try {
      const parsed = JSON.parse(out);
      let mutated = false;
      const walk = (node) => {
        if (Array.isArray(node)) return node.map(walk);
        if (node !== null && typeof node === "object") {
          const copy = {};
          for (const [k, v] of Object.entries(node)) {
            if (isSensitiveBodyKey(k)) {
              mutated = true;
              copy[k] = "[REDACTED]";
            } else {
              copy[k] = walk(v);
            }
          }
          return copy;
        }
        return node;
      };
      const cleaned = walk(parsed);
      return mutated ? JSON.stringify(cleaned) : out;
    } catch {
      // Fall through to raw regex redaction for truncated or non-JSON bodies
    }
  }

  return redactSensitiveJsonFieldsFallback(out);
}

export function redactResponseSnippet(bodyText, maxLen = 300) {
  const redacted = redactBodyText(bodyText || "");
  return String(redacted).slice(0, maxLen);
}

function shellEscapeSingle(str) {
  return `'${String(str).replace(/'/g, `'\\''`)}'`;
}

function makeTerminalSafeJsonText(rawText) {
  return String(rawText).replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, (ch) => {
    const code = ch.charCodeAt(0).toString(16).padStart(4, "0");
    return `\\u${code}`;
  });
}

export function buildCurlCmd({ method, url, headers, bodyText }) {
  const safeUrl = redactUrl(url);
  const safeHeaders = redactHeaders(headers);
  const parts = [`curl -i -sS -X ${method}`, shellEscapeSingle(safeUrl)];
  for (const [k, v] of Object.entries(safeHeaders)) {
    parts.push("-H", shellEscapeSingle(`${k}: ${v}`));
  }
  if (bodyText !== null && bodyText !== undefined) {
    const safeBody = redactBodyText(bodyText);
    const bytes = Buffer.byteLength(safeBody, "utf8");
    if (bytes > 512) {
      const preview = makeTerminalSafeJsonText(safeBody.slice(0, 120));
      parts.push(
        "-d",
        shellEscapeSingle(`${preview}... /* truncated ${bytes} bytes total */`)
      );
    } else {
      parts.push("-d", shellEscapeSingle(makeTerminalSafeJsonText(safeBody)));
    }
  }
  return parts.join(" ");
}

function interpolatePath(pathTemplate, pathParams = {}, vars = {}) {
  let resolved = String(pathTemplate || "/");
  resolved = resolved.replace(/\$\{([^}]+)\}/g, (_, key) => {
    const val = vars[key] ?? pathParams[key] ?? "";
    return encodeURIComponent(String(val));
  });
  resolved = resolved.replace(/\{([^}]+)\}/g, (_, key) => {
    const val = pathParams[key] ?? vars[key] ?? "";
    return encodeURIComponent(String(val));
  });
  return resolved;
}

function buildTargetUrl(baseUrlObj, pathTemplate, pathParams, queryParams, vars) {
  const basePath = baseUrlObj.pathname.replace(/\/+$/, "");
  const routePath = interpolatePath(pathTemplate, pathParams, vars);
  const fullPath = `${basePath}${routePath.startsWith("/") ? routePath : `/${routePath}`}`;
  const url = new URL(baseUrlObj.origin + fullPath);
  for (const [k, v] of Object.entries(queryParams || {})) {
    if (v !== undefined && v !== null) {
      url.searchParams.set(k, String(v));
    }
  }
  return url.toString();
}

/**
 * Lightweight recursive-descent JSON raw-token extractor for exact numeric echo comparison
 * (preserves tokens outside IEEE-754 safe integer precision like 9007199254740993).
 */
export function extractJsonFieldToken(jsonText, fieldPath) {
  if (typeof jsonText !== "string" || !jsonText.trim()) return { found: false };
  const s = jsonText;
  let idx = 0;

  function skipWs() {
    while (idx < s.length && /\s/.test(s[idx])) idx += 1;
  }

  function readStringToken() {
    const start = idx;
    idx += 1; // opening quote
    while (idx < s.length) {
      const ch = s[idx];
      if (ch === "\\") {
        idx += 2;
        continue;
      }
      if (ch === '"') {
        idx += 1;
        const rawToken = s.slice(start, idx);
        return { rawToken, value: JSON.parse(rawToken) };
      }
      idx += 1;
    }
    throw new Error("Unterminated string");
  }

  function readValueSpan() {
    skipWs();
    const start = idx;
    const ch = s[idx];
    if (ch === '"') {
      const { rawToken, value } = readStringToken();
      return { rawToken, value, type: "string" };
    }
    if (ch === "{") {
      idx += 1;
      skipWs();
      const entries = new Map();
      if (s[idx] === "}") {
        idx += 1;
        return { rawToken: s.slice(start, idx), entries, type: "object" };
      }
      while (idx < s.length) {
        skipWs();
        if (s[idx] !== '"') throw new Error("Expected object key");
        const keyInfo = readStringToken();
        skipWs();
        if (s[idx] !== ":") throw new Error("Expected colon");
        idx += 1;
        const valSpan = readValueSpan();
        entries.set(keyInfo.value, valSpan);
        skipWs();
        if (s[idx] === ",") {
          idx += 1;
          continue;
        }
        if (s[idx] === "}") {
          idx += 1;
          break;
        }
        throw new Error("Expected comma or brace");
      }
      return { rawToken: s.slice(start, idx), entries, type: "object" };
    }
    if (ch === "[") {
      idx += 1;
      skipWs();
      const items = [];
      if (s[idx] === "]") {
        idx += 1;
        return { rawToken: s.slice(start, idx), items, type: "array" };
      }
      while (idx < s.length) {
        items.push(readValueSpan());
        skipWs();
        if (s[idx] === ",") {
          idx += 1;
          continue;
        }
        if (s[idx] === "]") {
          idx += 1;
          break;
        }
        throw new Error("Expected comma or bracket");
      }
      return { rawToken: s.slice(start, idx), items, type: "array" };
    }
    // Primitive (number, boolean, null)
    while (idx < s.length && !/[\s,\]}]/.test(s[idx])) idx += 1;
    const rawToken = s.slice(start, idx);
    if (!rawToken) throw new Error("Empty token");
    let value;
    try {
      value = JSON.parse(rawToken);
    } catch {
      value = rawToken;
    }
    return { rawToken, value, type: "primitive" };
  }

  let root;
  try {
    root = readValueSpan();
  } catch {
    return { found: false };
  }

  const segments = String(fieldPath || "").split(".").filter(Boolean);
  let cur = root;
  for (const seg of segments) {
    const isArr = seg.endsWith("[]");
    const key = isArr ? seg.slice(0, -2) : seg;
    if (cur.type !== "object" || !cur.entries.has(key)) {
      return { found: false };
    }
    cur = cur.entries.get(key);
    if (isArr) {
      if (cur.type !== "array" || cur.items.length === 0) {
        return { found: false };
      }
      cur = cur.items[0];
    }
  }
  return {
    found: true,
    rawToken: cur.rawToken,
    value: cur.value,
    type: cur.type,
  };
}

function numericEchoMatches(sentText, sentValue, echoedToken, echoedValue) {
  const cleanSent = String(sentText ?? sentValue ?? "").trim();
  const cleanEcho = String(echoedToken ?? echoedValue ?? "").trim();
  if (/^-?\d+$/.test(cleanSent) && /^-?\d+$/.test(cleanEcho)) {
    // Compare exact arbitrary-precision integer representation (handles MAX_SAFE_INTEGER + 1)
    if (cleanSent === "-0" || cleanEcho === "-0") {
      return cleanSent === cleanEcho;
    }
    return BigInt(cleanSent) === BigInt(cleanEcho);
  }
  const nSent = Number(cleanSent);
  const nEcho = Number(cleanEcho);
  if (Number.isFinite(nSent) && Number.isFinite(nEcho)) {
    if (Object.is(nSent, -0) !== Object.is(nEcho, -0)) return false;
    return nSent === nEcho;
  }
  return cleanSent === cleanEcho;
}

function requestOnce({ method, url, headers, bodyText, timeoutMs }) {
  return new Promise((resolve) => {
    const target = new URL(url);
    const transport = target.protocol === "https:" ? https : http;
    const reqHeaders = { ...headers };
    if (bodyText !== null && bodyText !== undefined) {
      if (!Object.keys(reqHeaders).some((k) => k.toLowerCase() === "content-type")) {
        reqHeaders["Content-Type"] = "application/json";
      }
      reqHeaders["Content-Length"] = String(Buffer.byteLength(bodyText, "utf8"));
    }

    const start = performance.now();
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      resolve({ ...result, latencyMs: Math.round((performance.now() - start) * 100) / 100 });
    };

    const req = transport.request(
      target,
      {
        method,
        headers: reqHeaders,
        timeout: timeoutMs,
      },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          finish({
            status: res.statusCode ?? 0,
            headers: res.headers,
            bodyText: text,
            timedOut: false,
            error: null,
          });
        });
      }
    );

    req.on("timeout", () => {
      req.destroy(new Error(`Request timed out after ${timeoutMs}ms`));
      finish({
        status: null,
        headers: {},
        bodyText: "",
        timedOut: true,
        error: `Timeout after ${timeoutMs}ms`,
      });
    });

    req.on("error", (err) => {
      finish({
        status: null,
        headers: {},
        bodyText: "",
        timedOut: false,
        error: err.message,
      });
    });

    if (bodyText !== null && bodyText !== undefined) {
      req.write(bodyText);
    }
    req.end();
  });
}

export function canonicalizeJsonText(rawText) {
  const text = String(rawText ?? "");
  if (!text.trim()) return "";
  function sortValue(val) {
    if (Array.isArray(val)) return val.map(sortValue);
    if (val !== null && typeof val === "object") {
      const sorted = {};
      for (const key of Object.keys(val).sort()) {
        sorted[key] = sortValue(val[key]);
      }
      return sorted;
    }
    return val;
  }
  try {
    return JSON.stringify(sortValue(JSON.parse(text)));
  } catch {
    return text.trim();
  }
}

function classifyMutationResult(testCase, resp, baseUrlObj, allowHosts) {
  const status = resp.status;
  if (resp.timedOut) {
    return { anomaly: "timeout", detail: resp.error || "Request timed out", secondaryAnomalies: [] };
  }
  if (resp.error || status === null) {
    return { anomaly: "network_error", detail: resp.error || "Network failure", secondaryAnomalies: [] };
  }
  if (status >= 500) {
    return { anomaly: "5xx", detail: `Server returned HTTP ${status}`, secondaryAnomalies: [] };
  }
  if (status >= 300 && status < 400 && resp.headers?.location) {
    try {
      const redirUrl = new URL(String(resp.headers.location), baseUrlObj.origin);
      if (redirUrl.protocol !== "http:" && redirUrl.protocol !== "https:") {
        return {
          anomaly: "unexpected_redirect",
          detail: `Blocked redirect to disallowed protocol '${redirUrl.protocol}'`,
          secondaryAnomalies: [],
        };
      }
      const allowedSet = new Set(allowHosts.map(normalizeHostname));
      const host = normalizeHostname(redirUrl.hostname);
      if (!isLoopbackHost(host) && !allowedSet.has(host)) {
        return {
          anomaly: "unexpected_redirect",
          detail: `Blocked redirect to non-allowlisted host '${host}'`,
          secondaryAnomalies: [],
        };
      }
    } catch {
      return {
        anomaly: "unexpected_redirect",
        detail: "Blocked malformed redirect Location header",
        secondaryAnomalies: [],
      };
    }
  }

  const findings = [];
  const exp = testCase.expectation || {};
  const is2xx = status >= 200 && status < 300;
  if (is2xx && exp.checkEchoExact && exp.targetFieldPath) {
    const tokenInfo = extractJsonFieldToken(resp.bodyText, exp.targetFieldPath);
    if (tokenInfo.found) {
      const sentText = exp.sentValueText ?? (exp.sentValue !== undefined ? String(exp.sentValue) : null);
      if (sentText !== null && !numericEchoMatches(sentText, exp.sentValue, tokenInfo.rawToken, tokenInfo.value)) {
        findings.push({
          anomaly: "body_mismatch",
          detail: `Silent value corruption on '${exp.targetFieldPath}': sent ${sentText}, echoed ${tokenInfo.rawToken}`,
        });
      }
    }
  }

  if (is2xx && exp.expectedOutcome === "reject_4xx") {
    findings.push({
      anomaly: "unexpected_2xx_on_invalid",
      detail: `Expected 4xx validation rejection for '${testCase.label}', got HTTP ${status}`,
    });
  }

  if (findings.length === 0) {
    return { anomaly: "none", detail: "", secondaryAnomalies: [] };
  }
  return {
    anomaly: findings[0].anomaly,
    detail: findings[0].detail,
    secondaryAnomalies: findings.slice(1),
  };
}

function createGuardState({ maxRequests }) {
  return {
    maxRequests,
    executed: 0,
    completed: 0,
    consecutiveThrottle: 0,
    totalThrottle: 0,
    abortedReason: null,
    tryReserve() {
      if (this.abortedReason) return false;
      if (this.executed >= this.maxRequests) {
        this.abortedReason = "max_requests_reached";
        return false;
      }
      this.executed += 1;
      return true;
    },
    recordResponse(status) {
      this.completed += 1;
      if (status === 429 || status === 503) {
        this.consecutiveThrottle += 1;
        this.totalThrottle += 1;
        if (this.consecutiveThrottle >= 5) {
          this.abortedReason = "circuit_breaker_consecutive_429_503";
        } else if (this.completed >= 10 && this.totalThrottle / this.completed > 0.5) {
          this.abortedReason = "circuit_breaker_high_429_503_rate";
        }
      } else {
        this.consecutiveThrottle = 0;
      }
    },
  };
}

function checkVerifyInvariants(verifyStep, bodyText) {
  let parsed;
  try {
    parsed = JSON.parse(bodyText);
  } catch {
    return ["Verify response was not valid JSON"];
  }
  const failures = [];
  for (const inv of verifyStep.invariants || []) {
    const actual = parsed?.[inv.field];
    if (typeof actual !== "number") continue;
    if (inv.op === "<=" && !(actual <= inv.value)) {
      failures.push(`${inv.field}=${actual} violated <= ${inv.value}`);
    } else if (inv.op === ">=" && !(actual >= inv.value)) {
      failures.push(`${inv.field}=${actual} violated >= ${inv.value}`);
    } else if (inv.op === "===" && actual !== inv.value) {
      failures.push(`${inv.field}=${actual} violated === ${inv.value}`);
    }
  }
  return failures;
}

function buildRootCauseClusters(cases, raceResults) {
  const clusters = new Map();

  for (const c of cases) {
    if (c.anomaly === "none") continue;
    const category = c.category || "uncategorized";
    const key = `${c.method}|${c.path}|${category}|${c.anomaly}|${c.status ?? "err"}`;
    if (!clusters.has(key)) {
      clusters.set(key, {
        clusterId: `cluster_${clusters.size + 1}`,
        method: c.method,
        path: c.path,
        category,
        anomaly: c.anomaly,
        status: c.status,
        severity: c.anomaly === "5xx" ? "critical" : c.anomaly === "timeout" ? "medium" : "high",
        count: 0,
        affectedFields: [],
        labels: [],
        sampleCaseIds: [],
        sampleDetail: c.anomalyDetail,
        sampleCurlCmd: c.curlCmd,
      });
    }
    const entry = clusters.get(key);
    entry.count += 1;
    if (c.targetField && !entry.affectedFields.includes(c.targetField)) {
      entry.affectedFields.push(c.targetField);
    }
    if (c.label && !entry.labels.includes(c.label)) {
      entry.labels.push(c.label);
    }
    if (entry.sampleCaseIds.length < 5) {
      entry.sampleCaseIds.push(c.id);
    }
  }

  for (const r of raceResults) {
    if (r.anomaly === "none") continue;
    const key = `${r.method}|${r.path}|concurrency_race|${r.anomaly}|${r.type}`;
    clusters.set(key, {
      clusterId: `cluster_${clusters.size + 1}`,
      method: r.method,
      path: r.path,
      category: "concurrency_race",
      anomaly: r.anomaly,
      status: r.statuses.join(","),
      severity: "critical",
      count: 1,
      affectedFields: [r.type],
      labels: [r.type],
      sampleCaseIds: [r.id],
      sampleDetail: r.anomalyDetail,
      sampleCurlCmd: r.sampleCurlCmd,
    });
  }

  return Array.from(clusters.values());
}

export function estimateRequestCount(payloads, concurrency = 10) {
  const baselines = (payloads.baselines || []).length;
  const cases = (payloads.cases || []).length;
  let raceSetup = 0;
  let raceBurst = 0;
  let raceVerify = 0;
  for (const plan of payloads.race_plans || []) {
    raceSetup += (plan.setupSteps || []).length;
    raceBurst += Math.min((plan.requests || []).length, concurrency);
    raceVerify += plan.verifyStep ? 1 : 0;
  }
  return {
    baselines,
    cases,
    raceSetup,
    raceBurst,
    raceVerify,
    total: baselines + cases + raceSetup + raceBurst + raceVerify,
  };
}

export function shouldFailOnAnomaly(summary, threshold) {
  if (!threshold) return false;
  const clusters = summary?.rootCauseClusters || [];
  if (threshold === "any") {
    return (summary?.totalAnomalies || 0) > 0;
  }
  if (threshold === "high") {
    return clusters.some((c) => c.severity === "critical" || c.severity === "high");
  }
  if (threshold === "critical") {
    return clusters.some((c) => c.severity === "critical");
  }
  return false;
}

export async function runGremlin({
  baseUrl,
  payloads,
  allowHosts = [],
  maxRequests = 200,
  concurrency = 10,
  timeoutMs = 5000,
  extraHeaders = {},
}) {
  const baseUrlObj = validateTargetUrl(baseUrl, allowHosts);
  const guard = createGuardState({ maxRequests });

  const mergedHeaders = (itemHeaders = {}) => ({
    ...extraHeaders,
    ...itemHeaders,
  });

  // 1. Baseline sanity checks
  const baselineResults = [];
  for (const base of payloads.baselines || []) {
    if (!guard.tryReserve()) break;
    const headers = mergedHeaders(base.headers);
    const bodyText = base.body !== null && base.body !== undefined ? JSON.stringify(base.body) : null;
    const url = buildTargetUrl(baseUrlObj, base.path, base.pathParams, base.queryParams, {});
    const resp = await requestOnce({
      method: base.method,
      url,
      headers,
      bodyText,
      timeoutMs,
    });
    guard.recordResponse(resp.status);
    const anomaly = resp.timedOut
      ? "timeout"
      : resp.error
        ? "network_error"
        : resp.status >= 500
          ? "5xx"
          : "none";
    baselineResults.push({
      id: base.id,
      method: base.method,
      path: base.path,
      status: resp.status,
      latencyMs: resp.latencyMs,
      anomaly,
      responseSnippet: redactResponseSnippet(resp.bodyText, 300),
      curlCmd: buildCurlCmd({ method: base.method, url, headers, bodyText }),
    });
  }

  // 2. Bounded concurrency mutation pool
  const mutationCases = payloads.cases || [];
  const caseResults = new Array(mutationCases.length);
  let nextIdx = 0;
  const workerCount = Math.max(1, Math.min(concurrency, mutationCases.length || 1));

  async function worker() {
    while (true) {
      if (guard.abortedReason) return;
      const idx = nextIdx;
      nextIdx += 1;
      if (idx >= mutationCases.length) return;
      if (!guard.tryReserve()) return;

      const tc = mutationCases[idx];
      const headers = mergedHeaders(tc.headers);
      const bodyText =
        tc.rawBody !== null && tc.rawBody !== undefined
          ? tc.rawBody
          : tc.body !== null && tc.body !== undefined
            ? JSON.stringify(tc.body)
            : null;
      const url = buildTargetUrl(baseUrlObj, tc.path, tc.pathParams, tc.queryParams, {});
      const resp = await requestOnce({
        method: tc.method,
        url,
        headers,
        bodyText,
        timeoutMs,
      });
      guard.recordResponse(resp.status);
      const classified = classifyMutationResult(tc, resp, baseUrlObj, allowHosts);

      caseResults[idx] = {
        id: tc.id,
        method: tc.method,
        path: tc.path,
        category: tc.category,
        label: tc.label,
        targetField: tc.targetField,
        status: resp.status,
        latencyMs: resp.latencyMs,
        anomaly: classified.anomaly,
        anomalyDetail: classified.detail,
        secondaryAnomalies: classified.secondaryAnomalies,
        probeTag: tc.probeTag || null,
        responseSnippet: redactResponseSnippet(resp.bodyText, 300),
        curlCmd: buildCurlCmd({ method: tc.method, url, headers, bodyText }),
      };
    }
  }

  if (mutationCases.length > 0 && !guard.abortedReason) {
    await Promise.all(Array.from({ length: workerCount }, () => worker()));
  }
  const executedCases = caseResults.filter(Boolean);

  // 3. Stateful burst race plans
  const raceResults = [];
  for (const plan of payloads.race_plans || []) {
    if (guard.abortedReason) break;
    const vars = {};
    let setupFailed = false;

    for (const step of plan.setupSteps || []) {
      if (!guard.tryReserve()) {
        setupFailed = true;
        break;
      }
      const headers = mergedHeaders(step.headers);
      const bodyText = step.body !== null && step.body !== undefined ? JSON.stringify(step.body) : null;
      const url = buildTargetUrl(baseUrlObj, step.path, {}, {}, vars);
      const resp = await requestOnce({
        method: step.method,
        url,
        headers,
        bodyText,
        timeoutMs,
      });
      guard.recordResponse(resp.status);
      if (resp.status === null || resp.status >= 400) {
        setupFailed = true;
        break;
      }
      try {
        const parsed = JSON.parse(resp.bodyText);
        for (const [varName, jsonKey] of Object.entries(step.extract || {})) {
          if (parsed?.[jsonKey] !== undefined) {
            vars[varName] = parsed[jsonKey];
          }
        }
      } catch {
        setupFailed = true;
        break;
      }
    }

    if (setupFailed) {
      raceResults.push({
        id: plan.id,
        type: plan.type,
        method: plan.method,
        path: plan.path,
        executedCount: 0,
        statuses: [],
        anomaly: "network_error",
        anomalyDetail: guard.abortedReason
          ? `Skipped/aborted due to guardrail: ${guard.abortedReason}`
          : "Setup step failed before burst wave",
        verifyFailures: [],
        sampleCurlCmd: "",
      });
      continue;
    }

    const waveLimit = Math.min(plan.requests.length, concurrency);
    const waveReqs = plan.requests.slice(0, waveLimit);
    const reservedReqs = [];
    for (const item of waveReqs) {
      if (!guard.tryReserve()) break;
      reservedReqs.push(item);
    }
    if (reservedReqs.length === 0) break;

    const burstUrl = buildTargetUrl(
      baseUrlObj,
      plan.pathTemplate || plan.path,
      plan.pathParams,
      plan.queryParams,
      vars
    );

    const settled = await Promise.allSettled(
      reservedReqs.map(async (item) => {
        const headers = mergedHeaders(item.headers);
        const bodyText = item.body !== null && item.body !== undefined ? JSON.stringify(item.body) : null;
        const resp = await requestOnce({
          method: plan.method,
          url: burstUrl,
          headers,
          bodyText,
          timeoutMs,
        });
        guard.recordResponse(resp.status);
        return { item, headers, bodyText, resp };
      })
    );

    const responses = settled
      .filter((s) => s.status === "fulfilled")
      .map((s) => s.value);
    const statuses = responses.map((r) => r.resp.status);
    const twoXxResponses = responses.filter((r) => r.resp.status >= 200 && r.resp.status < 300);
    const fiveXxCount = responses.filter((r) => r.resp.status !== null && r.resp.status >= 500).length;

    let verifyFailures = [];
    if (plan.verifyStep && !guard.abortedReason && guard.tryReserve()) {
      const verifyUrl = buildTargetUrl(
        baseUrlObj,
        plan.verifyStep.pathTemplate,
        plan.pathParams,
        {},
        vars
      );
      const vResp = await requestOnce({
        method: plan.verifyStep.method,
        url: verifyUrl,
        headers: mergedHeaders({}),
        bodyText: null,
        timeoutMs,
      });
      guard.recordResponse(vResp.status);
      if (vResp.status >= 200 && vResp.status < 300) {
        verifyFailures = checkVerifyInvariants(plan.verifyStep, vResp.bodyText);
      }
    }

    const inv = plan.invariant || {};
    const anomalyReasons = [];
    const truncatedByBudget = reservedReqs.length < waveLimit;
    const distinct2xxBodyCount =
      twoXxResponses.length === 0
        ? 0
        : new Set(twoXxResponses.map((r) => canonicalizeJsonText(r.resp.bodyText || ""))).size;

    if (inv.max2xx !== undefined && twoXxResponses.length > inv.max2xx) {
      anomalyReasons.push(`Expected at most ${inv.max2xx} 2xx response(s), observed ${twoXxResponses.length}`);
    }
    if (inv.forbid5xx && fiveXxCount > 0) {
      anomalyReasons.push(`Observed ${fiveXxCount} 5xx response(s) during concurrent burst`);
    }
    if (inv.forbidConflicting2xx && twoXxResponses.length > 1) {
      const distinctRequestBodies = new Set(twoXxResponses.map((r) => r.bodyText || ""));
      if (distinctRequestBodies.size > 1) {
        anomalyReasons.push(
          `Idempotency key accepted ${distinctRequestBodies.size} conflicting request bodies with 2xx (${twoXxResponses.length} total)`
        );
      }
    }
    if (
      inv.maxDistinct2xxBodies !== undefined &&
      twoXxResponses.length > 1 &&
      distinct2xxBodyCount > inv.maxDistinct2xxBodies
    ) {
      anomalyReasons.push(
        `Expected at most ${inv.maxDistinct2xxBodies} distinct 2xx response body(ies), observed ${distinct2xxBodyCount}`
      );
    }
    if (verifyFailures.length > 0) {
      anomalyReasons.push(`Post-burst verify invariant(s) failed: ${verifyFailures.join("; ")}`);
    }

    const sampleCurlCmds = [];
    const seenSampleBodies = new Set();
    const curlSourcePool =
      plan.type === "idempotency_conflict_burst"
        ? [...twoXxResponses, ...responses]
        : responses.slice(0, 1);
    const maxSamples = plan.type === "idempotency_conflict_burst" ? 2 : 1;
    for (const sample of curlSourcePool) {
      const bodyKey = sample.bodyText || "";
      if (seenSampleBodies.has(bodyKey)) continue;
      seenSampleBodies.add(bodyKey);
      sampleCurlCmds.push(
        buildCurlCmd({
          method: plan.method,
          url: burstUrl,
          headers: sample.headers,
          bodyText: sample.bodyText,
        })
      );
      if (sampleCurlCmds.length >= maxSamples) break;
    }

    raceResults.push({
      id: plan.id,
      type: plan.type,
      method: plan.method,
      path: plan.path,
      targetUrl: redactUrl(burstUrl),
      executedCount: responses.length,
      statuses,
      twoXxCount: twoXxResponses.length,
      distinct2xxBodyCount,
      truncatedByBudget,
      verifyFailures,
      anomaly: anomalyReasons.length > 0 ? "race_inconsistency" : "none",
      anomalyDetail: anomalyReasons.join(" | "),
      sampleCurlCmd: sampleCurlCmds[0] || "",
      sampleCurlCmds,
    });
  }

  const anomalyCounts = {};
  const secondaryAnomalyCounts = {};
  for (const c of executedCases) {
    anomalyCounts[c.anomaly] = (anomalyCounts[c.anomaly] || 0) + 1;
    for (const sec of c.secondaryAnomalies || []) {
      secondaryAnomalyCounts[sec.anomaly] = (secondaryAnomalyCounts[sec.anomaly] || 0) + 1;
    }
  }
  for (const r of raceResults) {
    anomalyCounts[r.anomaly] = (anomalyCounts[r.anomaly] || 0) + 1;
  }

  const clusters = buildRootCauseClusters(executedCases, raceResults);

  return {
    metadata: {
      baseUrl: baseUrlObj.origin,
      seed: payloads.seed,
      maxRequests,
      concurrency,
      timeoutMs,
      totalRequestsExecuted: guard.executed,
      abortedReason: guard.abortedReason,
      timestamp: new Date().toISOString(),
    },
    summary: {
      baselinesTotal: baselineResults.length,
      casesTotal: executedCases.length,
      racePlansTotal: raceResults.length,
      anomalyCounts,
      secondaryAnomalyCounts,
      totalAnomalies: clusters.reduce((sum, c) => sum + c.count, 0),
      rootCauseClusters: clusters,
    },
    baselines: baselineResults,
    cases: executedCases,
    raceResults,
  };
}

function parseCliArgs(argv) {
  const opts = {
    baseUrl: "",
    payloadsPath: "",
    outPath: "",
    allowHosts: [],
    maxRequests: 200,
    concurrency: 10,
    timeoutMs: 5000,
    headers: {},
    authEnv: "",
    dryRun: false,
    failOnAnomaly: "",
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const next = argv[i + 1];
    if (arg === "--base-url" && next) {
      opts.baseUrl = next;
      i += 1;
    } else if (arg === "--payloads" && next) {
      opts.payloadsPath = next;
      i += 1;
    } else if (arg === "--out" && next) {
      opts.outPath = next;
      i += 1;
    } else if (arg === "--allow-host" && next) {
      opts.allowHosts.push(...next.split(",").map((s) => s.trim()).filter(Boolean));
      i += 1;
    } else if (arg === "--max-requests" && next) {
      opts.maxRequests = Number(next);
      i += 1;
    } else if (arg === "--concurrency" && next) {
      opts.concurrency = Number(next);
      i += 1;
    } else if (arg === "--timeout-ms" && next) {
      opts.timeoutMs = Number(next);
      i += 1;
    } else if (arg === "--header" && next) {
      const colon = next.indexOf(":");
      if (colon <= 0) throw new Error(`Invalid --header format '${next}'. Expected 'Name: Value'.`);
      const k = next.slice(0, colon).trim();
      const v = next.slice(colon + 1).trim();
      opts.headers[k] = v;
      i += 1;
    } else if (arg === "--auth-env" && next) {
      opts.authEnv = next;
      i += 1;
    } else if (arg === "--dry-run") {
      opts.dryRun = true;
    } else if (arg === "--fail-on-anomaly" && next) {
      opts.failOnAnomaly = next.trim().toLowerCase();
      i += 1;
    } else {
      throw new Error(`Unknown or incomplete argument: ${arg}`);
    }
  }

  if (!opts.baseUrl || !opts.payloadsPath || (!opts.outPath && !opts.dryRun)) {
    throw new Error(
      "Usage: node scripts/runner.mjs --base-url <url> --payloads <path> [--out <path> | --dry-run]"
    );
  }
  if (!Number.isInteger(opts.maxRequests) || opts.maxRequests < 1) {
    throw new Error("--max-requests must be a positive integer");
  }
  if (!Number.isInteger(opts.concurrency) || opts.concurrency < 1) {
    throw new Error("--concurrency must be a positive integer");
  }
  if (!Number.isFinite(opts.timeoutMs) || opts.timeoutMs < 100) {
    throw new Error("--timeout-ms must be >= 100");
  }
  if (opts.failOnAnomaly && !["critical", "high", "any"].includes(opts.failOnAnomaly)) {
    throw new Error("--fail-on-anomaly must be one of: critical, high, any");
  }
  if (opts.authEnv && !opts.dryRun) {
    const token = process.env[opts.authEnv];
    if (!token) {
      throw new Error(`Environment variable '${opts.authEnv}' specified via --auth-env is empty or unset.`);
    }
    opts.headers.Authorization = token.startsWith("Bearer ") ? token : `Bearer ${token}`;
  }
  return opts;
}

async function main() {
  const opts = parseCliArgs(process.argv.slice(2));
  const payloads = JSON.parse(fs.readFileSync(opts.payloadsPath, "utf8"));

  if (opts.dryRun) {
    const baseUrlObj = validateTargetUrl(opts.baseUrl, opts.allowHosts);
    const estimate = estimateRequestCount(payloads, opts.concurrency);
    const payload = {
      dryRun: true,
      baseUrl: baseUrlObj.origin,
      maxRequests: opts.maxRequests,
      concurrency: opts.concurrency,
      timeoutMs: opts.timeoutMs,
      exceedsMaxRequests: estimate.total > opts.maxRequests,
      estimatedRequests: estimate,
    };
    console.log(JSON.stringify(payload, null, 2));
    return;
  }

  const results = await runGremlin({
    baseUrl: opts.baseUrl,
    payloads,
    allowHosts: opts.allowHosts,
    maxRequests: opts.maxRequests,
    concurrency: opts.concurrency,
    timeoutMs: opts.timeoutMs,
    extraHeaders: opts.headers,
  });

  const outDir = path.dirname(opts.outPath);
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(opts.outPath, JSON.stringify(results, null, 2) + "\n", "utf8");

  console.log(
    `Executed ${results.metadata.totalRequestsExecuted} requests ` +
      `(${results.summary.casesTotal} mutations, ${results.summary.racePlansTotal} race waves). ` +
      `Clusters detected: ${results.summary.rootCauseClusters.length} -> ${opts.outPath}`
  );

  if (shouldFailOnAnomaly(results.summary, opts.failOnAnomaly)) {
    console.error(
      `[gremlin-runner] Failing run due to --fail-on-anomaly ${opts.failOnAnomaly}`
    );
    process.exit(2);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((err) => {
    console.error(`[gremlin-runner] Error: ${err.message}`);
    process.exit(1);
  });
}
