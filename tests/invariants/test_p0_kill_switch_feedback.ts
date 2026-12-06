import http from 'node:http';
import { afterEach, describe, expect, it } from 'vitest';
import { WebSocketServer } from 'ws';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

function makeFill(overrides: Partial<FillProposal>): FillProposal {
  return {
    order_id: `ks-ord-${Math.random().toString(16).slice(2)}`,
    trade_id: crypto.randomUUID(),
    seq: 1,
    symbol: 'GOVT-10Y',
    side: 'BUY',
    fill_price: 100.0,
    quantity: 10,
    mid_price_at_fill: 100.0,
    fair_value_at_fill: 100.0,
    counterparty_type: 'NOISE_FLOW',
    quote_age_ms: 10,
    snipe_score: 0,
    ts_ms: 10_000,
    ...overrides,
  };
}

describe('Phase 1 (AEGIS-P0-001): Immediate Durable Kill-Switch Feedback & Rollback Safety', () => {
  const cleanups: Array<() => Promise<void>> = [];

  afterEach(async () => {
    delete process.env.AEGIS_ADMIN_TOKEN;
    while (cleanups.length > 0) {
      const fn = cleanups.pop()!;
      await fn();
    }
  });

  it('external POST /api/trades triggering MAX_DRAWDOWN_KILL_SWITCH immediately delivers POLICY_FEEDBACK over WS', async () => {
    const receivedPolicies: Array<{ halted: boolean; halt_reason: string | null }> = [];
    const quantHttp = http.createServer((_req, res) => {
      res.writeHead(200).end('ok');
    });
    const wss = new WebSocketServer({ server: quantHttp, path: '/ws/stream' });
    wss.on('connection', (ws) => {
      ws.on('message', (raw) => {
        const msg = JSON.parse(raw.toString()) as {
          type: string;
          payload: { halted: boolean; halt_reason: string | null };
        };
        if (msg.type === 'POLICY_FEEDBACK') {
          receivedPolicies.push(msg.payload);
        }
      });
    });
    await new Promise<void>((r) => quantHttp.listen(0, '127.0.0.1', () => r()));
    const qAddr = quantHttp.address();
    if (!qAddr || typeof qAddr === 'string') throw new Error('quantHttp bind failed');

    cleanups.push(async () => {
      await new Promise<void>((r) => wss.close(() => r()));
      await new Promise<void>((r) => quantHttp.close(() => r()));
    });

    const db2 = await createTestDb();
    const tradeToken = 'test1-admin-token';
    const gw2 = new AegisGateway(db2, {
      adminToken: tradeToken,
      quantWsUrl: `ws://127.0.0.1:${qAddr.port}/ws/stream`,
      quantHttpUrl: `http://127.0.0.1:${qAddr.port}`,
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gw2.close());
    await gw2.initializeRun();
    gw2.connectToQuantCore();
    await gw2.listen(0);
    await new Promise((r) => setTimeout(r, 120));
    const gAddr2 = gw2.server.address();
    if (!gAddr2 || typeof gAddr2 === 'string') throw new Error('gw2 bind failed');
    const url2 = `http://127.0.0.1:${gAddr2.port}`;
    const tradeHeaders = { 'Content-Type': 'application/json', 'x-aegis-admin-token': tradeToken };

    // Trade 1: BUY 10 @ 100
    await fetch(`${url2}/api/trades`, {
      method: 'POST',
      headers: tradeHeaders,
      body: JSON.stringify(makeFill({ order_id: `ks2-b-${gw2.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 })),
    });
    // Trade 2: SELL 10 @ 98 -> realizedPnL = -20 -> 20% drawdown on capital 100 -> Trade 3 triggers MAX_DRAWDOWN_KILL_SWITCH on external POST /api/trades!
    await fetch(`${url2}/api/trades`, {
      method: 'POST',
      headers: tradeHeaders,
      body: JSON.stringify(makeFill({ order_id: `ks2-s-${gw2.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 })),
    });
    receivedPolicies.length = 0;

    const triggerOrderId = `ks2-trig-${gw2.getRunId()}`;
    const trigResp = await fetch(`${url2}/api/trades`, {
      method: 'POST',
      headers: tradeHeaders,
      body: JSON.stringify(makeFill({ order_id: triggerOrderId, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 })),
    });
    expect(trigResp.status).toBe(422);
    const trigBody = (await trigResp.json()) as {
      accepted: boolean;
      triggerKillSwitch: boolean;
      feedbackDelivered?: boolean;
      violations: Array<{ rule_code: string }>;
    };
    expect(trigBody.accepted).toBe(false);
    expect(trigBody.triggerKillSwitch).toBe(true);
    expect(trigBody.feedbackDelivered).toBe(true);
    expect(trigBody.violations.map((v) => v.rule_code)).toContain('MAX_DRAWDOWN_KILL_SWITCH');
    expect(gw2.isHalted()).toBe(true);
    expect(gw2.isDbLocked()).toBe(true);
    expect(
      receivedPolicies.some((p) => p.halted === true && p.halt_reason === 'MAX_DRAWDOWN_KILL_SWITCH'),
    ).toBe(true);

    // Duplicate kill-switch event replay returns identical rejection cleanly
    const replayResp = await fetch(`${url2}/api/trades`, {
      method: 'POST',
      headers: tradeHeaders,
      body: JSON.stringify(makeFill({ order_id: triggerOrderId, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 })),
    });
    const replayBody = (await replayResp.json()) as { deduplicated?: boolean; accepted: boolean };
    expect(replayBody.accepted).toBe(false);
    expect(replayBody.deduplicated).toBe(true);

    // Concurrent requests during halt all reject fail-closed
    const concResults = await Promise.all(
      Array.from({ length: 15 }, (_, idx) =>
        fetch(`${url2}/api/trades`, {
          method: 'POST',
          headers: tradeHeaders,
          body: JSON.stringify(
            makeFill({ order_id: `ks2-conc-${idx}-${gw2.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
          ),
        }).then((r) => r.json() as Promise<{ accepted: boolean; violations: Array<{ rule_code: string }> }>),
      ),
    );
    expect(concResults.every((r) => r.accepted === false)).toBe(true);
    expect(concResults.every((r) => r.violations.some((v) => v.rule_code === 'KILL_SWITCH_ACTIVE'))).toBe(
      true,
    );
  });

  it('delivers kill-switch feedback via HTTP /api/policy fallback when WS is down, and surfaces failure when all channels fail', async () => {
    let httpReceived: Record<string, unknown> | null = null;
    const quantHttpOnly = http.createServer((req, res) => {
      if (req.method === 'POST' && req.url === '/api/policy') {
        let data = '';
        req.on('data', (c) => {
          data += String(c);
        });
        req.on('end', () => {
          httpReceived = JSON.parse(data) as Record<string, unknown>;
          res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ ok: true }));
        });
        return;
      }
      res.writeHead(404).end();
    });
    await new Promise<void>((r) => quantHttpOnly.listen(0, '127.0.0.1', () => r()));
    const qPort = (quantHttpOnly.address() as { port: number }).port;
    cleanups.push(() => new Promise<void>((r) => quantHttpOnly.close(() => r())));

    const db = await createTestDb();
    const gw = new AegisGateway(db, {
      quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
      quantHttpUrl: `http://127.0.0.1:${qPort}`,
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gw.close());
    await gw.initializeRun();

    await gw.submitFillAtomic(
      makeFill({ order_id: `httpfb-b-${gw.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gw.submitFillAtomic(
      makeFill({ order_id: `httpfb-s-${gw.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );
    const ksRes = await gw.submitFillAtomic(
      makeFill({ order_id: `httpfb-ks-${gw.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
    );
    expect(ksRes.triggerKillSwitch).toBe(true);
    expect(ksRes.feedbackDelivered).toBe(true);
    expect(httpReceived?.halted).toBe(true);
    expect(httpReceived?.halt_reason).toBe('MAX_DRAWDOWN_KILL_SWITCH');
    expect(gw.getFeedbackDeliveryState().pendingRetry).toBe(false);

    // Now simulate total communication failure (no WS, no Redis, unreachable HTTP endpoint)
    const deadServer = http.createServer();
    await new Promise<void>((r) => deadServer.listen(0, '127.0.0.1', () => r()));
    const deadPort = (deadServer.address() as { port: number }).port;
    await new Promise<void>((r) => deadServer.close(() => r()));

    const dbFail = await createTestDb();
    const gwFail = new AegisGateway(dbFail, {
      quantWsUrl: `ws://127.0.0.1:${deadPort}/ws/stream`,
      quantHttpUrl: `http://127.0.0.1:${deadPort}`,
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gwFail.close());
    await gwFail.initializeRun();
    await gwFail.submitFillAtomic(
      makeFill({ order_id: `fail-b-${gwFail.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gwFail.submitFillAtomic(
      makeFill({ order_id: `fail-s-${gwFail.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );
    const failKs = await gwFail.submitFillAtomic(
      makeFill({ order_id: `fail-ks-${gwFail.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
    );
    expect(failKs.triggerKillSwitch).toBe(true);
    expect(failKs.feedbackDelivered).toBe(false);
    expect(gwFail.getFeedbackDeliveryState().pendingRetry).toBe(true);
    expect(gwFail.getFeedbackDeliveryState().failures).toBeGreaterThanOrEqual(1);
    expect(gwFail.isHalted()).toBe(true);
  });

  it('requires explicit authorized reset for recovery', async () => {
    process.env.AEGIS_ADMIN_TOKEN = 'secret-operator-token';
    const db = await createTestDb();
    const gw = new AegisGateway(db, {
      quantHttpUrl: 'http://127.0.0.1:1',
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gw.close());
    await gw.initializeRun();
    await gw.listen(0);
    const gUrl = `http://127.0.0.1:${(gw.server.address() as { port: number }).port}`;

    await gw.submitFillAtomic(
      makeFill({ order_id: `rec-b-${gw.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gw.submitFillAtomic(
      makeFill({ order_id: `rec-s-${gw.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );
    await gw.submitFillAtomic(
      makeFill({ order_id: `rec-ks-${gw.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
    );
    expect(gw.isHalted()).toBe(true);

    // Unauthorized reset rejected 403
    const unauthReset = await fetch(`${gUrl}/api/reset`, { method: 'POST' });
    expect(unauthReset.status).toBe(403);
    expect(gw.isHalted()).toBe(true);

    // Authorized toggle without authorize_reset rejected 409 for MAX_DRAWDOWN_KILL_SWITCH lock
    const badToggle = await fetch(`${gUrl}/api/kill-switch/toggle`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-aegis-admin-token': 'secret-operator-token' },
      body: JSON.stringify({ halted: false }),
    });
    expect(badToggle.status).toBe(409);
    expect(gw.isHalted()).toBe(true);

    // Explicit authorized reset recovers cleanly with new runId
    const prevRunId = gw.getRunId();
    const okReset = await fetch(`${gUrl}/api/reset`, {
      method: 'POST',
      headers: { 'x-aegis-admin-token': 'secret-operator-token' },
    });
    expect(okReset.status).toBe(200);
    expect(gw.isHalted()).toBe(false);
    expect(gw.isDbLocked()).toBe(false);
    expect(gw.getRunId()).not.toBe(prevRunId);
  });

  it('preserves clean rollback on DB failure without halting gateway or emitting feedback', async () => {
    // Transaction rollback boundary check: failing DB tx leaves gateway halted=false & emits zero feedback
    const innerDb = await createTestDb();
    let failNextTx = false;
    const proxyDb: DbClient = {
      backend: innerDb.backend,
      query: innerDb.query.bind(innerDb),
      exec: innerDb.exec.bind(innerDb),
      close: innerDb.close.bind(innerDb),
      withTransaction: async (fn) =>
        innerDb.withTransaction(async (tx) => {
          const out = await fn(tx);
          if (failNextTx) {
            throw new Error('FORCED_TX_ROLLBACK');
          }
          return out;
        }),
    };
    const gwRollback = new AegisGateway(proxyDb, {
      quantHttpUrl: 'http://127.0.0.1:1',
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gwRollback.close());
    await gwRollback.initializeRun();
    await gwRollback.submitFillAtomic(
      makeFill({ order_id: `rb-b-${gwRollback.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gwRollback.submitFillAtomic(
      makeFill({ order_id: `rb-s-${gwRollback.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );

    failNextTx = true;
    await expect(
      gwRollback.submitFillAtomic(
        makeFill({ order_id: `rb-ks-${gwRollback.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
      ),
    ).rejects.toThrow('FORCED_TX_ROLLBACK');
    expect(gwRollback.isHalted()).toBe(false);
    expect(gwRollback.isDbLocked()).toBe(false);
    expect(gwRollback.getFeedbackDeliveryState().attempts).toBe(0);
    const outboxAfterRollback = await innerDb.query<{ cnt: number }>(
      'SELECT COUNT(*)::int AS cnt FROM policy_outbox WHERE run_id = $1',
      [gwRollback.getRunId()],
    );
    expect(Number(outboxAfterRollback.rows[0]?.cnt ?? 0)).toBe(0);
  });

  it('fails closed on unset or invalid AEGIS_ADMIN_TOKEN across all operator endpoints and validates inputs against NaN/Inf/negative payloads', async () => {
    delete process.env.AEGIS_ADMIN_TOKEN;
    const db = await createTestDb();
    const gwUnset = new AegisGateway(db, { adminToken: '' });
    cleanups.push(() => gwUnset.close());
    await gwUnset.initializeRun();
    await gwUnset.listen(0);
    const uUrl = `http://127.0.0.1:${(gwUnset.server.address() as { port: number }).port}`;

    for (const [ep, body] of [
      ['/api/chaos', { latency_ms: 100 }],
      ['/api/shock', { symbol: 'GOVT-10Y', bps_jump: 10 }],
      ['/api/policy/config', { maxQuoteAgeMs: 600 }],
      ['/api/kill-switch/toggle', { halted: true }],
      ['/api/reset', {}],
      ['/api/trades', makeFill({})],
      ['/api/postmortem', {}],
    ] as const) {
      const res = await fetch(`${uUrl}${ep}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-aegis-admin-token': 'any-token' },
        body: JSON.stringify(body),
      });
      expect(res.status).toBe(403);
    }

    // Wrong token & valid token checks when configured
    const dbAuth = await createTestDb();
    const gwAuth = new AegisGateway(dbAuth, { adminToken: 'phase16-strong-secret' });
    cleanups.push(() => gwAuth.close());
    await gwAuth.initializeRun();
    await gwAuth.listen(0);
    const aUrl = `http://127.0.0.1:${(gwAuth.server.address() as { port: number }).port}`;

    for (const [ep, body] of [
      ['/api/chaos', { latency_ms: 10 }],
      ['/api/trades', makeFill({})],
      ['/api/postmortem', {}],
    ] as const) {
      const badRes = await fetch(`${aUrl}${ep}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-aegis-admin-token': 'wrong-secret' },
        body: JSON.stringify(body),
      });
      expect(badRes.status).toBe(403);
    }

    // Invalid numeric inputs on authenticated /api/trades fail closed 422 INVALID_INPUT without SQL 500
    for (const badBody of [
      { symbol: 'GOVT-10Y', side: 'BUY', fill_price: 'NaN', quantity: 10, mid_price_at_fill: 100, quote_age_ms: 5, ts_ms: Date.now() },
      { symbol: 'GOVT-10Y', side: 'BUY', fill_price: null, quantity: 10, mid_price_at_fill: 100, quote_age_ms: 5, ts_ms: Date.now() },
      { symbol: 'GOVT-10Y', side: 'BUY', fill_price: -10, quantity: 10, mid_price_at_fill: 100, quote_age_ms: 5, ts_ms: Date.now() },
      { symbol: 'GOVT-10Y', side: 'BUY', fill_price: 100, quantity: 0, mid_price_at_fill: 100, quote_age_ms: 5, ts_ms: Date.now() },
      { symbol: 'GOVT-10Y', side: 'BUY', fill_price: 100, quantity: 1.5, mid_price_at_fill: 100, quote_age_ms: 5, ts_ms: Date.now() },
      { symbol: 'GOVT-10Y', side: 'BUY', fill_price: 100, quantity: 10, mid_price_at_fill: 100, quote_age_ms: -5, ts_ms: Date.now() },
      [],
    ]) {
      const r = await fetch(`${aUrl}/api/trades`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-aegis-admin-token': 'phase16-strong-secret' },
        body: JSON.stringify(badBody),
      });
      expect(r.status).toBe(422);
      const parsed = (await r.json()) as { violations: Array<{ rule_code: string }> };
      expect(parsed.violations.some((v) => v.rule_code === 'INVALID_INPUT')).toBe(true);
    }

    const badFiniteShock = await fetch(`${aUrl}/api/shock`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-aegis-admin-token': 'phase16-strong-secret' },
      body: JSON.stringify({ symbol: 'GOVT-10Y', bps_jump: 'Infinity' }),
    });
    expect(badFiniteShock.status).toBe(400);

    const goodChaos = await fetch(`${aUrl}/api/chaos`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-aegis-admin-token': 'phase16-strong-secret' },
      body: JSON.stringify({ latency_ms: 15 }),
    });
    expect(goodChaos.status).toBe(200);
  });

  it('persists kill-switch feedback in PostgreSQL policy_outbox across crash/restart, HTTP failures, and concurrent flush claims', async () => {
    let returnStatus = 500;
    const deliveredEvents: Array<{ event_id?: string; token?: string; halted?: boolean }> = [];
    const quantSrv = http.createServer((req, res) => {
      if (req.method === 'POST' && req.url === '/api/policy') {
        let raw = '';
        req.on('data', (c) => {
          raw += String(c);
        });
        req.on('end', () => {
          if (returnStatus !== 200) {
            res.writeHead(returnStatus).end('err');
            return;
          }
          const body = JSON.parse(raw) as { event_id?: string; halted?: boolean };
          deliveredEvents.push({
            event_id: body.event_id,
            halted: body.halted,
            token: String(req.headers['x-aegis-admin-token'] ?? ''),
          });
          res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ ok: true }));
        });
        return;
      }
      res.writeHead(404).end();
    });
    await new Promise<void>((r) => quantSrv.listen(0, '127.0.0.1', () => r()));
    const qPort = (quantSrv.address() as { port: number }).port;
    cleanups.push(() => new Promise<void>((r) => quantSrv.close(() => r())));

    // Share one underlying PGlite executor across simulated process restart without closing DB handle on gw1 exit
    const sharedDb = await createTestDb();
    const nonClosingDb: DbClient = {
      backend: sharedDb.backend,
      query: sharedDb.query.bind(sharedDb),
      exec: sharedDb.exec.bind(sharedDb),
      withTransaction: sharedDb.withTransaction.bind(sharedDb),
      close: async () => {},
    };
    cleanups.push(() => sharedDb.close());

    const gw1 = new AegisGateway(nonClosingDb, {
      quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
      quantHttpUrl: `http://127.0.0.1:${qPort}`,
      adminToken: 'outbox-test-token',
      recoverLockedRun: true,
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    await gw1.initializeRun();
    await gw1.listen(0);
    const gw1Url = `http://127.0.0.1:${(gw1.server.address() as { port: number }).port}`;

    await gw1.submitFillAtomic(
      makeFill({ order_id: `ob-b-${gw1.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gw1.submitFillAtomic(
      makeFill({ order_id: `ob-s-${gw1.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );
    const ksRes = await gw1.submitFillAtomic(
      makeFill({ order_id: `ob-ks-${gw1.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
    );
    expect(ksRes.triggerKillSwitch).toBe(true);
    expect(ksRes.feedbackDelivered).toBe(false);
    expect(await gw1.getOutboxStats()).toEqual({ pending: 1, delivered: 0, failed: 0 });

    const health1 = (await (await fetch(`${gw1Url}/api/health`)).json()) as {
      outbox: { pending: number; delivered: number; failed: number };
    };
    expect(health1.outbox).toEqual({ pending: 1, delivered: 0, failed: 0 });
    const prevRunId = gw1.getRunId();
    // Simulate gateway process crash
    await gw1.close();

    // Quant recovers; two standby gateways recover & concurrently flush using SKIP LOCKED
    returnStatus = 200;
    const gw2a = new AegisGateway(nonClosingDb, {
      quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
      quantHttpUrl: `http://127.0.0.1:${qPort}`,
      adminToken: 'outbox-test-token',
      recoverLockedRun: true,
    });
    const gw2b = new AegisGateway(nonClosingDb, {
      quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
      quantHttpUrl: `http://127.0.0.1:${qPort}`,
      adminToken: 'outbox-test-token',
      recoverLockedRun: true,
    });
    cleanups.push(() => gw2a.close());
    cleanups.push(() => gw2b.close());

    await Promise.all([
      gw2a.initializeRun({ recoverLockedRun: true, recoverRunId: prevRunId }),
      gw2b.initializeRun({ recoverLockedRun: true, recoverRunId: prevRunId }),
    ]);
    expect(gw2a.getRunId()).toBe(prevRunId);
    expect(gw2a.isHalted()).toBe(true);
    expect(gw2a.isDbLocked()).toBe(true);
    expect(deliveredEvents.length).toBe(1);
    expect(deliveredEvents[0]?.halted).toBe(true);
    expect(deliveredEvents[0]?.token).toBe('outbox-test-token');
    expect(typeof deliveredEvents[0]?.event_id).toBe('string');
    expect(await gw2a.getOutboxStats()).toEqual({ pending: 0, delivered: 1, failed: 0 });

    const postCrashFill = await gw2a.submitFillAtomic(
      makeFill({ order_id: `ob-after-${prevRunId}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    expect(postCrashFill.accepted).toBe(false);
    expect(postCrashFill.violations.map((v) => v.rule_code)).toContain('KILL_SWITCH_ACTIVE');
  });

  it('honors configurable httpFeedbackTimeoutMs and avoids premature 500ms aborts under default budget', async () => {
    let deliveredCount = 0;
    const slowQuantSrv = http.createServer((req, res) => {
      if (req.method === 'POST' && req.url === '/api/policy') {
        setTimeout(() => {
          deliveredCount += 1;
          if (!res.headersSent) {
            res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ ok: true }));
          }
        }, 650);
        return;
      }
      res.writeHead(404).end();
    });
    await new Promise<void>((r) => slowQuantSrv.listen(0, '127.0.0.1', () => r()));
    const slowPort = (slowQuantSrv.address() as { port: number }).port;
    cleanups.push(() => new Promise<void>((r) => slowQuantSrv.close(() => r())));

    // Tight configured override (100ms) aborts before 650ms response
    const dbTight = await createTestDb();
    const gwTight = new AegisGateway(dbTight, {
      quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
      quantHttpUrl: `http://127.0.0.1:${slowPort}`,
      adminToken: 'timeout-token',
      httpFeedbackTimeoutMs: 100,
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gwTight.close());
    await gwTight.initializeRun();
    await gwTight.submitFillAtomic(
      makeFill({ order_id: `to-b-${gwTight.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gwTight.submitFillAtomic(
      makeFill({ order_id: `to-s-${gwTight.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );
    const resTight = await gwTight.submitFillAtomic(
      makeFill({ order_id: `to-ks-${gwTight.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
    );
    expect(resTight.triggerKillSwitch).toBe(true);
    expect(resTight.feedbackDelivered).toBe(false);

    // Default 1500ms budget tolerates 650ms Quant latency (previously aborted at hardcoded 500ms)
    const dbDefault = await createTestDb();
    const gwDefault = new AegisGateway(dbDefault, {
      quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
      quantHttpUrl: `http://127.0.0.1:${slowPort}`,
      adminToken: 'timeout-token',
      policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
    });
    cleanups.push(() => gwDefault.close());
    await gwDefault.initializeRun();
    await gwDefault.submitFillAtomic(
      makeFill({ order_id: `ok-b-${gwDefault.getRunId()}`, side: 'BUY', quantity: 10, fill_price: 100, mid_price_at_fill: 100 }),
    );
    await gwDefault.submitFillAtomic(
      makeFill({ order_id: `ok-s-${gwDefault.getRunId()}`, side: 'SELL', quantity: 10, fill_price: 98, mid_price_at_fill: 100 }),
    );
    const resDefault = await gwDefault.submitFillAtomic(
      makeFill({ order_id: `ok-ks-${gwDefault.getRunId()}`, side: 'BUY', quantity: 5, fill_price: 98, mid_price_at_fill: 98 }),
    );
    expect(resDefault.triggerKillSwitch).toBe(true);
    expect(resDefault.feedbackDelivered).toBe(true);
    expect(deliveredCount).toBeGreaterThanOrEqual(1);
  });
});
