import http from "node:http";
import { pathToFileURL } from "node:url";

const VALID_CURRENCIES = new Set(["USD", "EUR", "THB"]);
const VALID_PAYMENT_METHODS = new Set(["card", "bank_transfer", "wallet"]);
const MAX_BODY_BYTES = 1024 * 1024; // 1 MiB safety limit for local demo

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function sendJson(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
  });
  res.end(body);
}

function readRawBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > MAX_BODY_BYTES) {
        const err = new Error("Payload too large");
        err.statusCode = 413;
        reject(err);
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function isValidIsoDateTime(value) {
  if (typeof value !== "string") return false;
  const match = value.match(
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|([+-])(\d{2}):(\d{2}))$/
  );
  if (!match) return false;

  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);

  if (month < 1 || month > 12 || day < 1 || day > 31) return false;
  if (hour > 23 || minute > 59 || second > 59) return false;

  if (match[7] !== "Z") {
    const offsetHour = Number(match[9]);
    const offsetMin = Number(match[10]);
    if (offsetHour > 14 || offsetMin > 59) return false;
    if (offsetHour === 14 && offsetMin > 0) return false;
  }

  // Verify exact calendar date (catches non-leap 2026-02-29, etc.)
  const probe = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
  return (
    probe.getUTCFullYear() === year &&
    probe.getUTCMonth() === month - 1 &&
    probe.getUTCDate() === day
  );
}

function isValidEmail(value) {
  return (
    typeof value === "string" &&
    /^[\x21-\x7e]+@[\x21-\x7e]+\.[\x21-\x7e]+$/.test(value) &&
    !/[\u200b\u202e\u0000]/.test(value)
  );
}

function hasAtMostTwoDecimals(value) {
  return (
    typeof value === "number" &&
    Number.isFinite(value) &&
    value > 0 &&
    value <= 1000000 &&
    /^\d+(?:\.\d{1,2})?$/.test(String(value))
  );
}

function safeDecodePathParam(rawValue) {
  try {
    return { ok: true, value: decodeURIComponent(rawValue) };
  } catch {
    return { ok: false, value: "" };
  }
}

function validateOptionalOrderFields(body) {
  if (body.customer_email !== undefined && !isValidEmail(body.customer_email)) {
    return "Invalid customer_email";
  }
  if (body.quantity !== undefined) {
    if (!Number.isInteger(body.quantity) || body.quantity < 1 || body.quantity > 100) {
      return "quantity must be an integer between 1 and 100";
    }
  }
  if (body.scheduled_at !== undefined && !isValidIsoDateTime(body.scheduled_at)) {
    return "Invalid scheduled_at ISO-8601 date-time";
  }
  if (body.shipping_address !== undefined) {
    if (typeof body.shipping_address !== "object" || body.shipping_address === null || Array.isArray(body.shipping_address)) {
      return "shipping_address must be an object";
    }
    if (
      typeof body.shipping_address.line1 !== "string" ||
      body.shipping_address.line1.length < 1 ||
      typeof body.shipping_address.city !== "string" ||
      body.shipping_address.city.length < 1 ||
      (body.shipping_address.postal_code !== undefined &&
        typeof body.shipping_address.postal_code !== "string")
    ) {
      return "shipping_address requires non-empty line1, city, and string postal_code";
    }
  }
  if (body.items !== undefined) {
    if (!Array.isArray(body.items)) {
      return "items must be an array";
    }
    for (const item of body.items) {
      if (
        typeof item !== "object" ||
        item === null ||
        typeof item.sku !== "string" ||
        item.sku.length < 1 ||
        !hasAtMostTwoDecimals(item.unit_price) ||
        !Number.isInteger(item.qty) ||
        item.qty < 1
      ) {
        return "Each item requires sku, 2-decimal positive unit_price (<= 1000000), and positive integer qty";
      }
    }
  }
  if (body.note !== undefined && body.note !== null && typeof body.note !== "string") {
    return "note must be a string or null";
  }
  if (typeof body.note === "string" && body.note.length > 500) {
    return "note exceeds maxLength 500";
  }
  return null;
}

/**
 * Create the Gremlin demo HTTP server with 3 intentional bugs:
 * 1) 500 crash when customer_name contains \u202e or \u0000
 * 2) Silent float rounding/truncation and missing negative/precision validation on amount
 * 3) Non-atomic 30ms read-modify-write race condition on POST /orders/:id/pay
 */
export function createDemoServer() {
  let seq = 1;
  const orders = new Map();

  // Seed one baseline order so GET /orders/ord_1 succeeds out of the box.
  orders.set("ord_1", {
    id: "ord_1",
    customer_name: "Seed Customer",
    customer_email: "seed@example.com",
    amount: 49.95,
    currency: "USD",
    quantity: 1,
    scheduled_at: "2026-12-30T10:00:00Z",
    status: "pending",
    charge_count: 0,
    remaining_stock: 1,
    created_at: new Date().toISOString(),
  });

  const server = http.createServer(async (req, res) => {
    const parsedUrl = new URL(req.url || "/", "http://127.0.0.1");
    const pathname = parsedUrl.pathname;
    const method = req.method || "GET";

    try {
      if (method === "GET" && pathname === "/health") {
        sendJson(res, 200, { status: "ok" });
        return;
      }

      if (method === "POST" && pathname === "/orders") {
        let raw;
        try {
          raw = await readRawBody(req);
        } catch (err) {
          sendJson(res, err.statusCode || 400, { error: "payload_too_large" });
          return;
        }

        let body;
        try {
          body = JSON.parse(raw);
        } catch {
          sendJson(res, 400, { error: "invalid_json" });
          return;
        }

        if (typeof body !== "object" || body === null || Array.isArray(body)) {
          sendJson(res, 400, { error: "validation_error", detail: "Body must be a JSON object" });
          return;
        }

        if (typeof body.customer_name !== "string") {
          sendJson(res, 400, { error: "validation_error", detail: "customer_name must be a string" });
          return;
        }

        // Intentional Bug 1: Unhandled Unicode/null-byte crash in customer_name
        if (body.customer_name.includes("\u202e") || body.customer_name.includes("\u0000")) {
          throw new Error("Fatal encoding failure: illegal control character in customer_name");
        }

        if (body.customer_name.length < 1 || body.customer_name.length > 120) {
          sendJson(res, body.customer_name.length > 50000 ? 413 : 400, {
            error: "validation_error",
            detail: "customer_name length must be between 1 and 120",
          });
          return;
        }

        if (typeof body.currency !== "string" || !VALID_CURRENCIES.has(body.currency)) {
          sendJson(res, 400, { error: "validation_error", detail: "Invalid currency" });
          return;
        }

        if (typeof body.amount !== "number" || !Number.isFinite(body.amount)) {
          sendJson(res, 400, { error: "validation_error", detail: "amount must be a finite number" });
          return;
        }

        const optionalError = validateOptionalOrderFields(body);
        if (optionalError) {
          sendJson(res, 400, { error: "validation_error", detail: optionalError });
          return;
        }

        // Intentional Bug 2: Silently rounds/corrupts float amounts and omits negative/precision checks
        const roundedAmount = Math.round(body.amount * 100) / 100;

        seq += 1;
        const orderId = `ord_${seq}`;
        const order = {
          id: orderId,
          customer_name: body.customer_name,
          customer_email: body.customer_email || "guest@example.com",
          amount: roundedAmount,
          currency: body.currency,
          quantity: body.quantity ?? 1,
          scheduled_at: body.scheduled_at || "2026-12-30T10:00:00Z",
          status: "pending",
          charge_count: 0,
          remaining_stock: 1,
          created_at: new Date().toISOString(),
        };
        orders.set(orderId, order);
        sendJson(res, 201, order);
        return;
      }

      const getOrderMatch = pathname.match(/^\/orders\/([^/]+)$/);
      if (method === "GET" && getOrderMatch) {
        const decoded = safeDecodePathParam(getOrderMatch[1]);
        if (!decoded.ok) {
          sendJson(res, 400, { error: "invalid_path_encoding" });
          return;
        }
        const orderId = decoded.value;
        const order = orders.get(orderId);
        if (!order) {
          sendJson(res, 404, { error: "order_not_found" });
          return;
        }
        sendJson(res, 200, order);
        return;
      }

      const payOrderMatch = pathname.match(/^\/orders\/([^/]+)\/pay$/);
      if (method === "POST" && payOrderMatch) {
        const decoded = safeDecodePathParam(payOrderMatch[1]);
        if (!decoded.ok) {
          sendJson(res, 400, { error: "invalid_path_encoding" });
          return;
        }
        const orderId = decoded.value;
        const order = orders.get(orderId);
        if (!order) {
          sendJson(res, 404, { error: "order_not_found" });
          return;
        }

        let raw;
        try {
          raw = await readRawBody(req);
        } catch (err) {
          sendJson(res, err.statusCode || 400, { error: "payload_too_large" });
          return;
        }

        let body;
        try {
          body = JSON.parse(raw);
        } catch {
          sendJson(res, 400, { error: "invalid_json" });
          return;
        }

        if (
          typeof body !== "object" ||
          body === null ||
          Array.isArray(body) ||
          typeof body.payment_method !== "string" ||
          !VALID_PAYMENT_METHODS.has(body.payment_method) ||
          !hasAtMostTwoDecimals(body.amount)
        ) {
          sendJson(res, 400, {
            error: "validation_error",
            detail: "Invalid payment_method or amount (must be positive, <= 1000000, max 2 decimals)",
          });
          return;
        }

        if (body.currency !== undefined && (typeof body.currency !== "string" || !VALID_CURRENCIES.has(body.currency))) {
          sendJson(res, 400, { error: "validation_error", detail: "Invalid currency" });
          return;
        }

        // Intentional Bug 3: Non-atomic read-modify-write + ignored Idempotency-Key
        if (order.status !== "pending" || order.remaining_stock <= 0) {
          sendJson(res, 409, { error: "already_paid_or_out_of_stock" });
          return;
        }

        await delay(30);

        order.remaining_stock -= 1;
        order.charge_count += 1;
        order.status = "paid";

        sendJson(res, 200, {
          order_id: order.id,
          status: order.status,
          charged_amount: body.amount,
          charge_count: order.charge_count,
          remaining_stock: order.remaining_stock,
          idempotency_key: req.headers["idempotency-key"] || null,
        });
        return;
      }

      sendJson(res, 404, { error: "not_found" });
    } catch (err) {
      console.error(`[demo-server] 500 ${method} ${pathname}:`, err.message);
      sendJson(res, 500, {
        error: "internal_server_error",
        detail: err.message,
      });
    }
  });

  return server;
}

function parseArgs(argv) {
  const opts = {
    host: process.env.HOST || "127.0.0.1",
    port: Number(process.env.PORT || 4010),
  };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--host" && argv[i + 1]) {
      opts.host = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--port" && argv[i + 1]) {
      opts.port = Number(argv[i + 1]);
      i += 1;
    }
  }
  return opts;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { host, port } = parseArgs(process.argv.slice(2));
  const server = createDemoServer();
  server.listen(port, host, () => {
    console.log(`Gremlin demo server listening on http://${host}:${port}`);
  });
  const shutdown = () => {
    server.close(() => process.exit(0));
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);
}
