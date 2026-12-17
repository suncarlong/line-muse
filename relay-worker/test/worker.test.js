// Worker unit tests: node --test test/  (no Cloudflare, mock D1 + env)
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { handleRequest, cleanupAcked, timingSafeEqual } from "../src/worker.js";

const CHANNEL_SECRET = "fake-test-channel-secret";
const POLL_TOKEN = "fake-test-poll-token";

// Minimal in-memory D1 stand-in: implements prepare/bind/run/all/first/batch
// for exactly the SQL shapes worker.js issues.
class MockD1 {
  constructor() { this.rows = []; this.seq = 0; this.charts = new Map(); }
  prepare(sql) {
    const db = this;
    return {
      _params: [],
      bind(...params) { this._params = params; return this; },
      async run() { return { meta: { changes: db._exec(sql, this._params) } }; },
      async all() { return { results: db._query(sql, this._params) }; },
      async first() { return db._query(sql, this._params)[0] ?? null; },
    };
  }
  async batch(statements) {
    const out = [];
    for (const s of statements) out.push(await s.run());
    return out;
  }
  _exec(sql, p) {
    if (sql.startsWith("INSERT OR IGNORE INTO events")) {
      const [id, receivedAt, payload] = p;
      if (this.rows.some((r) => r.webhook_event_id === id)) return 0;
      this.rows.push({ seq: ++this.seq, webhook_event_id: id,
                       received_at: receivedAt, payload, acked_at: null });
      return 1;
    }
    if (sql.startsWith("UPDATE events SET acked_at") && sql.includes("IN (")) {
      const [now, ...ids] = p; let n = 0;
      for (const r of this.rows)
        if (r.acked_at === null && ids.includes(r.webhook_event_id)) { r.acked_at = now; n++; }
      return n;
    }
    if (sql.startsWith("UPDATE events SET acked_at") && sql.includes("seq <=")) {
      const [now, cursor] = p; let n = 0;
      for (const r of this.rows)
        if (r.acked_at === null && r.seq <= cursor) { r.acked_at = now; n++; }
      return n;
    }
    if (sql.includes("INSERT INTO chart_images")) {
      const [name, png, now] = p;
      this.charts.set(name, { name, png_base64: png, updated_at: now });
      return 1;
    }
    if (sql.startsWith("DELETE FROM chart_images")) {
      let n = 0;
      for (const [name, row] of this.charts)
        if (row.updated_at < p[0]) { this.charts.delete(name); n++; }
      return n;
    }
    if (sql.startsWith("DELETE FROM events")) {
      const before = this.rows.length;
      this.rows = this.rows.filter(
        (r) => !(r.acked_at !== null && r.acked_at < p[0]));
      return before - this.rows.length;
    }
    throw new Error(`MockD1: unhandled SQL: ${sql}`);
  }
  _query(sql, p) {
    if (sql.includes("COUNT(*)")) {
      return [{ unacked: this.rows.filter((r) => r.acked_at === null).length }];
    }
    if (sql.includes("FROM chart_images")) {
      const row = this.charts.get(p[0]);
      return row ? [{ png_base64: row.png_base64 }] : [];
    }
    if (sql.startsWith("SELECT seq,")) {
      const [cursor, limit] = p;
      return this.rows
        .filter((r) => r.seq > cursor && r.acked_at === null)
        .sort((a, b) => a.seq - b.seq)
        .slice(0, limit)
        .map(({ seq, webhook_event_id, received_at, payload }) =>
          ({ seq, webhook_event_id, received_at, payload }));
    }
    throw new Error(`MockD1: unhandled SQL: ${sql}`);
  }
}

function makeEnv() {
  return { DB: new MockD1(), LINE_CHANNEL_SECRET: CHANNEL_SECRET, POLL_TOKEN };
}

function sign(body, secret = CHANNEL_SECRET) {
  return createHmac("sha256", secret).update(body).digest("base64");
}

function webhookRequest(events, { secret = CHANNEL_SECRET, signature } = {}) {
  const body = JSON.stringify({ destination: "Ubot", events });
  return new Request("https://relay.example/webhook", {
    method: "POST",
    headers: { "content-type": "application/json",
               "x-line-signature": signature ?? sign(body, secret) },
    body,
  });
}

function lineEvent(id, text = "Fed 利率怎麼看") {
  return { type: "message", webhookEventId: id, timestamp: 1765000000000,
           source: { type: "group", groupId: "Cgroup1", userId: "Uuser1" },
           message: { id: `m-${id}`, type: "text", text } };
}

const auth = { authorization: `Bearer ${POLL_TOKEN}` };

test("webhook: valid signature stores events, LINE Verify (empty) is 200", async () => {
  const env = makeEnv();
  let res = await handleRequest(webhookRequest([]), env);
  assert.equal(res.status, 200);
  assert.equal(env.DB.rows.length, 0);

  res = await handleRequest(webhookRequest([lineEvent("e1"), lineEvent("e2")]), env);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.stored, 2);
  assert.equal(env.DB.rows.length, 2);
});

test("webhook: bad signature is 401 and stores nothing", async () => {
  const env = makeEnv();
  const res = await handleRequest(
    webhookRequest([lineEvent("e1")], { secret: "wrong-secret" }), env);
  assert.equal(res.status, 401);
  assert.equal(env.DB.rows.length, 0);

  const noSig = new Request("https://relay.example/webhook", {
    method: "POST", body: JSON.stringify({ events: [lineEvent("e2")] }) });
  assert.equal((await handleRequest(noSig, env)).status, 401);
  assert.equal(env.DB.rows.length, 0);
});

test("webhook: redelivered event dedupes by webhookEventId", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest([lineEvent("e1")]), env);
  const res = await handleRequest(webhookRequest([lineEvent("e1")]), env);
  const body = await res.json();
  assert.equal(body.stored, 0);
  assert.equal(body.duplicates, 1);
  assert.equal(env.DB.rows.length, 1);
});

test("pull: requires bearer token", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest([lineEvent("e1")]), env);
  const noAuth = await handleRequest(
    new Request("https://relay.example/pull"), env);
  assert.equal(noAuth.status, 401);
  const badAuth = await handleRequest(new Request("https://relay.example/pull",
    { headers: { authorization: "Bearer nope" } }), env);
  assert.equal(badAuth.status, 401);
});

test("pull: cursor + limit + next_cursor, oldest first", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest(
    [lineEvent("e1"), lineEvent("e2"), lineEvent("e3")]), env);

  let res = await handleRequest(new Request(
    "https://relay.example/pull?cursor=0&limit=2", { headers: auth }), env);
  let body = await res.json();
  assert.deepEqual(body.events.map((e) => e.webhook_event_id), ["e1", "e2"]);
  assert.equal(body.events[0].event.message.text, "Fed 利率怎麼看");
  assert.equal(body.next_cursor, "2");

  res = await handleRequest(new Request(
    `https://relay.example/pull?cursor=${body.next_cursor}&limit=50`,
    { headers: auth }), env);
  body = await res.json();
  assert.deepEqual(body.events.map((e) => e.webhook_event_id), ["e3"]);
  assert.equal(body.next_cursor, "3");

  res = await handleRequest(new Request(
    "https://relay.example/pull?cursor=3", { headers: auth }), env);
  body = await res.json();
  assert.equal(body.events.length, 0);
  assert.equal(body.next_cursor, "3"); // cursor does not regress
});

test("ack: by ids is idempotent and acked events leave pull", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest([lineEvent("e1"), lineEvent("e2")]), env);
  const ackReq = () => new Request("https://relay.example/ack", {
    method: "POST", headers: { ...auth, "content-type": "application/json" },
    body: JSON.stringify({ ids: ["e1"] }) });

  let body = await (await handleRequest(ackReq(), env)).json();
  assert.equal(body.acked, 1);
  body = await (await handleRequest(ackReq(), env)).json(); // again: no-op
  assert.equal(body.acked, 0);

  const pull = await (await handleRequest(new Request(
    "https://relay.example/pull?cursor=0", { headers: auth }), env)).json();
  assert.deepEqual(pull.events.map((e) => e.webhook_event_id), ["e2"]);
});

test("ack: by cursor covers VM-restart case; unauthorized ack is 401", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest([lineEvent("e1"), lineEvent("e2")]), env);
  const bad = await handleRequest(new Request("https://relay.example/ack", {
    method: "POST", body: JSON.stringify({ cursor: 2 }) }), env);
  assert.equal(bad.status, 401);

  const body = await (await handleRequest(new Request(
    "https://relay.example/ack", {
      method: "POST", headers: { ...auth, "content-type": "application/json" },
      body: JSON.stringify({ cursor: 2 }) }), env)).json();
  assert.equal(body.acked, 2);
});

test("health: bearer required, reports unacked count", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest([lineEvent("e1"), lineEvent("e2")]), env);
  assert.equal((await handleRequest(
    new Request("https://relay.example/health"), env)).status, 401);
  const body = await (await handleRequest(new Request(
    "https://relay.example/health", { headers: auth }), env)).json();
  assert.equal(body.ok, true);
  assert.equal(body.unacked, 2);
});

test("cleanup: deletes acked older than 7 days, never unacked", async () => {
  const env = makeEnv();
  await handleRequest(webhookRequest(
    [lineEvent("old-acked"), lineEvent("fresh-acked"), lineEvent("pending")]), env);
  const now = Date.now();
  env.DB.rows[0].acked_at = now - 8 * 24 * 3600 * 1000;
  env.DB.rows[1].acked_at = now - 1 * 24 * 3600 * 1000;
  assert.equal(await cleanupAcked(env, now), 1);
  assert.deepEqual(env.DB.rows.map((r) => r.webhook_event_id),
                   ["fresh-acked", "pending"]);
});

test("timingSafeEqual basics; unknown route 404, wrong method 405", async () => {
  assert.equal(timingSafeEqual("abc", "abc"), true);
  assert.equal(timingSafeEqual("abc", "abd"), false);
  assert.equal(timingSafeEqual("abc", "abcd"), false);
  const env = makeEnv();
  assert.equal((await handleRequest(
    new Request("https://relay.example/nope"), env)).status, 404);
  assert.equal((await handleRequest(
    new Request("https://relay.example/pull", { method: "POST" }), env)).status, 405);
});

test("chart png upload then public get; bad name/auth rejected", async () => {
  const env = makeEnv();
  const pngB64 = Buffer.from([0x89, 0x50, 0x4e, 0x47]).toString("base64");
  const post = (body, token) => handleRequest(new Request(
    "https://relay.example/chart", {
      method: "POST",
      headers: { "content-type": "application/json",
                 ...(token ? { authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify(body),
    }), env);
  assert.equal((await post({ name: "2330-20261211", png_base64: pngB64 })).status, 401);
  assert.equal((await post({ name: "../evil", png_base64: pngB64 }, POLL_TOKEN)).status, 400);
  assert.equal((await post({ name: "2330-20261211", png_base64: pngB64 }, POLL_TOKEN)).status, 200);
  const got = await handleRequest(
    new Request("https://relay.example/chart/2330-20261211.png"), env);
  assert.equal(got.status, 200);
  assert.equal(got.headers.get("content-type"), "image/png");
  const bytes = new Uint8Array(await got.arrayBuffer());
  assert.deepEqual([...bytes], [0x89, 0x50, 0x4e, 0x47]);
  const missing = await handleRequest(
    new Request("https://relay.example/chart/9999-20261211.png"), env);
  assert.equal(missing.status, 404);
});
