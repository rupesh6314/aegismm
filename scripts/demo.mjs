import { randomUUID } from 'node:crypto';

const GATEWAY_URL = (process.env.GATEWAY_URL ?? 'http://127.0.0.1:8090').replace(/\/+$/, '');
const QUANT_URL = (process.env.QUANT_URL ?? 'http://127.0.0.1:8001').replace(/\/+$/, '');
const WAIT_TIMEOUT_MS = Number(process.env.DEMO_WAIT_TIMEOUT_MS ?? '150000');
const SEED_WAIT_MS = Number(process.env.DEMO_SEED_WAIT_MS ?? '2500');
const ADMIN_TOKEN = (process.env.AEGIS_ADMIN_TOKEN ?? '').trim();

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function fetchJson(url, options) {
  const res = await fetch(url, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options?.headers ?? {}),
    },
  });
  const text = await res.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = { raw: text };
  }
  return { ok: res.ok, status: res.status, body };
}

async function waitForServicesReady() {
  const start = Date.now();
  let lastQuant = null;
  let lastGw = null;

  while (Date.now() - start < WAIT_TIMEOUT_MS) {
    try {
      const q = await fetchJson(`${QUANT_URL}/health`);
      lastQuant = q;
      const g = await fetchJson(`${GATEWAY_URL}/api/health`);
      lastGw = g;
      if (
        q.ok &&
        g.ok &&
        g.body &&
        g.body.status === 'ok' &&
        g.body.quantConnected === true &&
        Number(g.body.seq ?? 0) >= 1
      ) {
        return { bootWaitMs: Date.now() - start, quantHealth: q.body, gatewayHealth: g.body };
      }
    } catch {
      // keep polling until timeout
    }
    await sleep(500);
  }

  throw new Error(
    `Services failed readiness check within ${WAIT_TIMEOUT_MS}ms. ` +
      `lastQuant=${JSON.stringify(lastQuant)} lastGw=${JSON.stringify(lastGw)}`,
  );
}

async function main() {
  const t0 = Date.now();
  const ready = await waitForServicesReady();

  const adminHeaders = ADMIN_TOKEN ? { 'x-aegis-admin-token': ADMIN_TOKEN } : {};

  const resetRes = await fetchJson(`${GATEWAY_URL}/api/reset`, {
    method: 'POST',
    headers: adminHeaders,
  });
  if (!resetRes.ok) {
    throw new Error(`POST /api/reset failed (${resetRes.status}): ${JSON.stringify(resetRes.body)}`);
  }

  const shockRes = await fetchJson(`${GATEWAY_URL}/api/shock`, {
    method: 'POST',
    headers: adminHeaders,
    body: JSON.stringify({ symbol: 'GOVT-10Y', bps_jump: 12 }),
  });
  if (!shockRes.ok) {
    throw new Error(`POST /api/shock failed (${shockRes.status}): ${JSON.stringify(shockRes.body)}`);
  }

  await sleep(SEED_WAIT_MS);

  const preSnap = await fetchJson(`${GATEWAY_URL}/api/snapshot`);
  if (!preSnap.ok || !preSnap.body) {
    throw new Error(`GET /api/snapshot failed (${preSnap.status})`);
  }
  const refQuote = Array.isArray(preSnap.body.quotes)
    ? preSnap.body.quotes.find((q) => q.symbol === 'GOVT-10Y')
    : null;
  const refMid = refQuote ? Number(refQuote.fair_value ?? refQuote.bid_price ?? 100.0) : 100.0;
  const nowMs = Date.now();

  const validTrade = await fetchJson(`${GATEWAY_URL}/api/trades`, {
    method: 'POST',
    headers: adminHeaders,
    body: JSON.stringify({
      order_id: `demo-valid-${randomUUID()}`,
      trade_id: randomUUID(),
      seq: Number(preSnap.body.seq ?? 1) + 100,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: Number(refMid.toFixed(4)),
      quantity: 10,
      mid_price_at_fill: Number(refMid.toFixed(4)),
      fair_value_at_fill: Number(refMid.toFixed(4)),
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 15,
      quote_issued_ts_ms: nowMs - 15,
      snipe_score: 0,
      ts_ms: nowMs,
    }),
  });
  if (!validTrade.ok || validTrade.body?.accepted !== true) {
    throw new Error(
      `Expected seeded valid trade to be accepted, got status=${validTrade.status} body=${JSON.stringify(validTrade.body)}`,
    );
  }

  const unknownTrade = await fetchJson(`${GATEWAY_URL}/api/trades`, {
    method: 'POST',
    headers: adminHeaders,
    body: JSON.stringify({
      order_id: `demo-unknown-${randomUUID()}`,
      trade_id: randomUUID(),
      seq: Number(preSnap.body.seq ?? 1) + 101,
      symbol: 'UNKNOWN-99Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 10,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      quote_issued_ts_ms: Date.now() - 10,
      snipe_score: 0,
      ts_ms: Date.now(),
    }),
  });
  const unknownCodes = Array.isArray(unknownTrade.body?.violations)
    ? unknownTrade.body.violations.map((v) => v.rule_code)
    : [];
  if (unknownTrade.body?.accepted !== false || !unknownCodes.includes('UNKNOWN_INSTRUMENT')) {
    throw new Error(
      `Expected UNKNOWN-99Y trade to fail closed with UNKNOWN_INSTRUMENT, got ${JSON.stringify(unknownTrade.body)}`,
    );
  }

  const finalSnap = await fetchJson(`${GATEWAY_URL}/api/snapshot`);
  if (!finalSnap.ok || !finalSnap.body) {
    throw new Error(`Final GET /api/snapshot failed (${finalSnap.status})`);
  }

  const snap = finalSnap.body;
  const quotesCount = Array.isArray(snap.quotes) ? snap.quotes.length : 0;
  if (quotesCount < 5) {
    throw new Error(`Expected >= 5 quoted instruments in snapshot, got ${quotesCount}`);
  }
  if (Number(snap.seq ?? 0) <= 0) {
    throw new Error(`Expected advancing tick seq > 0, got ${snap.seq}`);
  }

  const summary = {
    demoOk: true,
    totalDurationMs: Date.now() - t0,
    bootWaitMs: ready.bootWaitMs,
    dbBackend: snap.dbBackend,
    seq: snap.seq,
    instrumentsQuoted: quotesCount,
    acceptedTrades: snap.telemetry?.acceptedTrades ?? 0,
    rejectedTrades: snap.telemetry?.rejectedTrades ?? 0,
    netDv01: snap.portfolioDv01?.net_dv01 ?? 0,
    grossDv01: snap.portfolioDv01?.gross_dv01 ?? 0,
    totalPnl: snap.telemetry?.totalPnl ?? 0,
    halted: Boolean(snap.halted),
  };

  console.log(JSON.stringify(summary, null, 2));
}

main().catch((err) => {
  console.error(
    JSON.stringify({
      demoOk: false,
      error: err instanceof Error ? err.message : String(err),
    }),
  );
  process.exit(1);
});
