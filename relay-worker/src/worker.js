// LINE webhook relay queue — Cloudflare Worker (thin layer only).
//
//   LINE Platform --POST /webhook--> verify x-line-signature (HMAC-SHA256)
//                                  -> INSERT OR IGNORE into D1 (dedupe by
//                                     webhookEventId) -> 200 immediately
//   VM heartbeat  --GET  /pull----> Bearer POLL_TOKEN; events seq>cursor,
//                                     not yet acked, oldest first
//                 --POST /ack-----> mark acked (by ids and/or cursor), idempotent
//                 --GET  /health--> ok + unacked count (Bearer required:
//                                     queue depth is operational info, and
//                                     the only legitimate caller is the VM)
//
// No analysis happens here. Secrets come from Worker secrets
// (LINE_CHANNEL_SECRET, POLL_TOKEN); never hard-code them.
// Status: DEPLOYED 2026-12-12, live at
// https://your-relay.example.workers.dev
// (webhook verified, groups bound, quota-0 replies confirmed).
// Redeploy MUST keep secrets (keep_bindings) — see ../DEPLOY.md.

const ACK_RETENTION_MS = 7 * 24 * 60 * 60 * 1000; // acked rows kept 7 days
const MAX_PULL_LIMIT = 200;
const DEFAULT_PULL_LIMIT = 50;

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

// Constant-time string comparison (length difference still leaks length,
// which is acceptable for fixed-format tokens/signatures).
export function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const enc = new TextEncoder();
  const ba = enc.encode(a);
  const bb = enc.encode(b);
  let diff = ba.length ^ bb.length;
  const len = Math.max(ba.length, bb.length);
  for (let i = 0; i < len; i++) {
    diff |= (ba[i % ba.length] ?? 0) ^ (bb[i % bb.length] ?? 0);
  }
  return diff === 0;
}

function base64FromBuffer(buf) {
  let binary = "";
  for (const byte of new Uint8Array(buf)) binary += String.fromCharCode(byte);
  return btoa(binary);
}

// LINE signature: base64(HMAC-SHA256(channelSecret, rawRequestBody)).
export async function verifyLineSignature(rawBody, signature, channelSecret) {
  if (!signature || !channelSecret) return false;
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw", enc.encode(channelSecret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"],
  );
  const mac = await crypto.subtle.sign("HMAC", key, enc.encode(rawBody));
  return timingSafeEqual(base64FromBuffer(mac), signature);
}

function isAuthorized(request, env) {
  if (!env.POLL_TOKEN) return false; // fail closed when secret unset
  const header = request.headers.get("authorization") || "";
  const match = /^Bearer\s+(.+)$/.exec(header);
  return match !== null && timingSafeEqual(match[1], env.POLL_TOKEN);
}

async function handleWebhook(request, env) {
  if (!env.LINE_CHANNEL_SECRET) {
    return jsonResponse({ ok: false, error: "channel secret not configured" }, 500);
  }
  const rawBody = await request.text();
  const signature = request.headers.get("x-line-signature");
  if (!(await verifyLineSignature(rawBody, signature, env.LINE_CHANNEL_SECRET))) {
    return jsonResponse({ ok: false, error: "invalid signature" }, 401);
  }
  let body;
  try {
    body = JSON.parse(rawBody);
  } catch {
    return jsonResponse({ ok: false, error: "invalid json" }, 400);
  }
  // LINE's Verify button sends {destination, events: []} -> 200, store nothing.
  const events = Array.isArray(body.events) ? body.events : [];
  const now = Date.now();
  const statements = [];
  let skipped = 0;
  for (const event of events) {
    const eventId = event?.webhookEventId || event?.message?.id;
    if (!eventId) { skipped += 1; continue; }
    statements.push(
      env.DB.prepare(
        "INSERT OR IGNORE INTO events (webhook_event_id, received_at, payload) VALUES (?, ?, ?)",
      ).bind(String(eventId), now, JSON.stringify(event)),
    );
  }
  let stored = 0;
  if (statements.length > 0) {
    const results = typeof env.DB.batch === "function"
      ? await env.DB.batch(statements)
      : await Promise.all(statements.map((s) => s.run()));
    for (const r of results) stored += r?.meta?.changes ?? 0;
  }
  return jsonResponse({
    ok: true,
    received: events.length,
    stored,
    duplicates: statements.length - stored,
    skipped,
  });
}

async function handlePull(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const url = new URL(request.url);
  const cursorParam = url.searchParams.get("cursor");
  const cursor = cursorParam === null || cursorParam === "" ? 0 : Number(cursorParam);
  if (!Number.isInteger(cursor) || cursor < 0) {
    return jsonResponse({ ok: false, error: "cursor must be a non-negative integer" }, 400);
  }
  let limit = Number(url.searchParams.get("limit") ?? DEFAULT_PULL_LIMIT);
  if (!Number.isFinite(limit)) limit = DEFAULT_PULL_LIMIT;
  limit = Math.min(Math.max(Math.trunc(limit), 1), MAX_PULL_LIMIT);

  const { results } = await env.DB.prepare(
    `SELECT seq, webhook_event_id, received_at, payload FROM events
     WHERE seq > ? AND acked_at IS NULL ORDER BY seq ASC LIMIT ?`,
  ).bind(cursor, limit).all();

  const events = (results || []).map((row) => ({
    seq: row.seq,
    cursor: String(row.seq),
    webhook_event_id: row.webhook_event_id,
    received_at: row.received_at,
    event: JSON.parse(row.payload),
  }));
  return jsonResponse({
    ok: true,
    events,
    next_cursor: events.length ? events[events.length - 1].cursor : String(cursor),
  });
}

async function handleAck(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid json" }, 400);
  }
  const ids = Array.isArray(body?.ids) ? body.ids.map(String) : [];
  const cursor = body?.cursor === undefined || body?.cursor === null
    ? null : Number(body.cursor);
  if (ids.length === 0 && (cursor === null || !Number.isInteger(cursor) || cursor < 0)) {
    return jsonResponse(
      { ok: false, error: "ack requires ids[] and/or a non-negative integer cursor" }, 400);
  }
  const now = Date.now();
  let acked = 0;
  if (ids.length > 0) {
    const placeholders = ids.map(() => "?").join(", ");
    const r = await env.DB.prepare(
      `UPDATE events SET acked_at = ? WHERE acked_at IS NULL
       AND webhook_event_id IN (${placeholders})`,
    ).bind(now, ...ids).run();
    acked += r?.meta?.changes ?? 0;
  }
  if (cursor !== null) {
    // Cursor ack covers the VM-restart case where it no longer knows ids.
    const r = await env.DB.prepare(
      "UPDATE events SET acked_at = ? WHERE acked_at IS NULL AND seq <= ?",
    ).bind(now, cursor).run();
    acked += r?.meta?.changes ?? 0;
  }
  // Idempotent: re-acking already-acked rows changes nothing, still 200.
  return jsonResponse({ ok: true, acked });
}

// Daily briefing page: fixed URL, overwritten on each generation.
// GET /briefing is public (group members tap the link); POST /briefing
// requires the POLL_TOKEN bearer (only the VM responder uploads).
async function handleBriefingGet(request, env) {
  const row = await env.DB.prepare(
    "SELECT html, updated_at FROM briefing_page WHERE id = 1",
  ).first();
  if (!row) {
    return new Response("簡報尚未產生", {
      status: 404,
      headers: { "content-type": "text/plain; charset=utf-8" },
    });
  }
  return new Response(row.html, {
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "no-store",
      "x-robots-tag": "noindex",
    },
  });
}

async function handleBriefingPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid json" }, 400);
  }
  const html = body?.html;
  if (typeof html !== "string" || html.length === 0 || html.length > 900000) {
    return jsonResponse({ ok: false, error: "html required (<=900k chars)" }, 400);
  }
  const now = Date.now();
  await env.DB.prepare(
    `INSERT INTO briefing_page (id, html, updated_at) VALUES (1, ?, ?)
     ON CONFLICT(id) DO UPDATE SET html = excluded.html,
       updated_at = excluded.updated_at`,
  ).bind(html, now).run();
  return jsonResponse({ ok: true, updated_at: now, bytes: html.length });
}

// Stock chart PNGs: POST /chart (Bearer, VM only) stores base64 PNG
// under <code>-<yyyymmdd>; GET /chart/<name>.png is public so LINE can
// fetch it for the Flex card hero image. Cron deletes >7-day rows.
const CHART_NAME_RE = /^[A-Za-z0-9]{1,12}-\d{8}$/;

async function handleChartPost(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid json" }, 400);
  }
  const name = body?.name;
  const png = body?.png_base64;
  if (typeof name !== "string" || !CHART_NAME_RE.test(name)
      || typeof png !== "string" || png.length === 0
      || png.length > 1400000) {
    return jsonResponse(
      { ok: false, error: "name/png_base64 invalid" }, 400);
  }
  const now = Date.now();
  await env.DB.prepare(
    `INSERT INTO chart_images (name, png_base64, updated_at)
     VALUES (?, ?, ?)
     ON CONFLICT(name) DO UPDATE SET png_base64 = excluded.png_base64,
       updated_at = excluded.updated_at`,
  ).bind(name, png, now).run();
  return jsonResponse({ ok: true, name, updated_at: now });
}

async function handleChartGet(name, env) {
  if (!CHART_NAME_RE.test(name)) {
    return jsonResponse({ ok: false, error: "not found" }, 404);
  }
  const row = await env.DB.prepare(
    "SELECT png_base64 FROM chart_images WHERE name = ?",
  ).bind(name).first();
  if (!row) {
    return jsonResponse({ ok: false, error: "not found" }, 404);
  }
  const binary = atob(row.png_base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new Response(bytes, {
    headers: {
      "content-type": "image/png",
      "cache-control": "public, max-age=86400",
      "x-robots-tag": "noindex",
    },
  });
}

async function handleHealth(request, env) {
  if (!isAuthorized(request, env)) {
    return jsonResponse({ ok: false, error: "unauthorized" }, 401);
  }
  const row = await env.DB.prepare(
    "SELECT COUNT(*) AS unacked FROM events WHERE acked_at IS NULL",
  ).first();
  return jsonResponse({ ok: true, unacked: row?.unacked ?? 0, time: Date.now() });
}

// Cron-triggered cleanup: acked rows older than 7 days are deleted.
// Unacked rows are never deleted here (delay is fine, loss is not).
export async function cleanupAcked(env, now = Date.now()) {
  const r = await env.DB.prepare(
    "DELETE FROM events WHERE acked_at IS NOT NULL AND acked_at < ?",
  ).bind(now - ACK_RETENTION_MS).run();
  // Chart images older than 7 days go too (no unbounded growth).
  await env.DB.prepare(
    "DELETE FROM chart_images WHERE updated_at < ?",
  ).bind(now - ACK_RETENTION_MS).run();
  return r?.meta?.changes ?? 0;
}

export async function handleRequest(request, env) {
  const { pathname } = new URL(request.url);
  const route = `${request.method} ${pathname}`;
  switch (route) {
    case "POST /webhook": return handleWebhook(request, env);
    case "GET /pull": return handlePull(request, env);
    case "POST /ack": return handleAck(request, env);
    case "GET /health": return handleHealth(request, env);
    case "GET /briefing": return handleBriefingGet(request, env);
    case "POST /briefing": return handleBriefingPost(request, env);
    case "POST /chart": return handleChartPost(request, env);
    default: {
      const chartMatch = /^\/chart\/([A-Za-z0-9-]+)\.png$/.exec(pathname);
      if (request.method === "GET" && chartMatch) {
        return handleChartGet(chartMatch[1], env);
      }
      if (["/webhook", "/pull", "/ack", "/health", "/briefing", "/chart"].includes(pathname)) {
        return jsonResponse({ ok: false, error: "method not allowed" }, 405);
      }
      return jsonResponse({ ok: false, error: "not found" }, 404);
    }
  }
}

export default {
  fetch: handleRequest,
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(cleanupAcked(env));
  },
};
