import { afterEach, describe, expect, it } from 'vitest';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import {
  AegisGateway,
  createRawRedisClient,
  type RedisStreamClient,
} from '../../src/gateway/src/gateway.js';
import type { FillProposal, TickEnvelope } from '../../src/gateway/src/types.js';
import { SimulatedRedisStream } from '../helpers/sim_redis.js';
import { createTestDb, isRealInfraMode } from '../helpers/test_infra.js';

function makeSampleTick(seq: number, orderId: string, tradeId: string): TickEnvelope {
  const fill: FillProposal = {
    order_id: orderId,
    trade_id: tradeId,
    seq,
    symbol: 'GOVT-10Y',
    side: 'BUY',
    fill_price: 100.0,
    quantity: 10,
    mid_price_at_fill: 100.0,
    fair_value_at_fill: 100.0,
    counterparty_type: 'NOISE_FLOW',
    quote_age_ms: 10,
    snipe_score: 0,
    ts_ms: 12000 + seq,
  };
  return {
    type: 'TICK_BUNDLE',
    seq,
    ts_ms: 12000 + seq,
    queue_lag_ms: 0,
    dropped_ticks_delta: 0,
    chaos: {
      latency_ms: 0,
      packet_loss_pct: 0,
      stale_quote_freeze: false,
      vol_multiplier: 1,
      predator_aggression: 1,
      blackout_active: false,
    },
    books: [],
    quotes: [],
    fill_proposals: [fill],
    mid_prices: { 'GOVT-10Y': 100.0 },
  };
}

describe('Phase 1 + 2.5: Idempotency & XAUTOCLAIM Exactly-Once Effect', () => {
  let db: DbClient | null = null;
  let gw: AegisGateway | null = null;

  afterEach(async () => {
    if (gw) {
      await gw.close();
      gw = null;
      db = null;
    } else if (db) {
      await db.close();
      db = null;
    }
  });

  it('(a) delivers the same order_id 5 times and applies exactly 1 fill', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db);
    await gw.initializeRun();

    const orderId = `det-order-id-${gw.getRunId()}`;
    const tradeId = gw.getRunId();
    const fill = makeSampleTick(1, orderId, tradeId).fill_proposals[0]!;
    const results = [];
    for (let i = 0; i < 5; i += 1) {
      results.push(await gw.submitFillAtomic(fill));
    }

    expect(results[0]?.accepted).toBe(true);
    expect(results[0]?.deduplicated).toBe(false);
    for (let i = 1; i < 5; i += 1) {
      expect(results[i]?.accepted).toBe(true);
      expect(results[i]?.deduplicated).toBe(true);
      expect(results[i]?.inventoryAfter).toBe(10);
    }

    const tradeCount = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM trades WHERE order_id = $1',
      [orderId],
    );
    expect(Number(tradeCount.rows[0]?.cnt)).toBe(1);

    const pos = await db.query<{ inventory: string | number }>(
      'SELECT inventory FROM positions WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'GOVT-10Y'],
    );
    expect(Number(pos.rows[0]?.inventory)).toBe(10);
  });

  it('(b) handles consumer crash between Postgres COMMIT and XACK; XAUTOCLAIM redelivery causes no second fill', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db);
    await gw.initializeRun();

    const orderId = `crash-xack-${gw.getRunId()}`;
    const tradeId = gw.getRunId();

    if (isRealInfraMode() && process.env.REDIS_URL) {
      const redisUrl = process.env.REDIS_URL;
      const streamKey = `aegis:test:stream:${Date.now()}`;
      const groupName = 'test-idemp-group';
      const c1 = createRawRedisClient(redisUrl);
      const c2 = createRawRedisClient(redisUrl);
      try {
        await c1.xgroup('CREATE', streamKey, groupName, '0', 'MKSTREAM');
        const env = makeSampleTick(10, orderId, tradeId);
        await c1.xadd(streamKey, '*', 'payload', JSON.stringify(env));

        // Consumer 1 reads, commits to real Postgres, then "crashes" before XACK
        const read = (await c1.xreadgroup(
          'GROUP',
          groupName,
          'consumer-crashed-1',
          'COUNT',
          1,
          'STREAMS',
          streamKey,
          '>',
        )) as Array<[string, Array<[string, string[]]>]>;
        const msg = read[0]?.[1]?.[0];
        expect(msg).toBeDefined();
        const rawPayload = msg![1][1]!;
        await gw.processTickEnvelope(JSON.parse(rawPayload) as TickEnvelope);
        c1.disconnect(); // Killed before XACK!

        await new Promise((r) => setTimeout(r, 120));

        // Consumer 2 reclaims via real Redis XAUTOCLAIM and XACKs after idempotent check
        const client2: RedisStreamClient = {
          xautoclaim: (k, g, c, m, s, ct, cnt) => c2.xautoclaim(k, g, c, m, s, ct, cnt),
          xack: (k, g, ...ids) => c2.xack(k, g, ...ids),
          xadd: (k, id, ...args) => c2.xadd(k, id, ...args),
          xpending: (k, g, s, e, cnt) => c2.xpending(k, g, s, e, cnt),
        };
        const reclaimed = await gw.reclaimPendingEntries(
          client2,
          streamKey,
          groupName,
          'consumer-recovery-2',
          50,
        );
        expect(reclaimed).toBe(1);

        const pendingSummary = (await c2.xpending(streamKey, groupName)) as [number, ...unknown[]];
        expect(Number(pendingSummary[0])).toBe(0);
      } finally {
        await c2.del(streamKey);
        c1.disconnect();
        c2.disconnect();
      }
    } else {
      const redis = new SimulatedRedisStream();
      const msgId = '1700000000000-0';
      const env = makeSampleTick(10, orderId, tradeId);
      redis.addEntry(msgId, 'gateway-crashed-1', JSON.stringify(env));
      redis.failNextAck = true;

      await expect(
        gw.processStreamMessages(redis, 'aegis:stream:ticks', 'gateway-ticks-group', [
          [msgId, ['payload', JSON.stringify(env)]],
        ]),
      ).rejects.toThrow('SIMULATED_CONSUMER_CRASH_BEFORE_XACK');

      expect(redis.ackCalls.length).toBe(0);

      const reclaimed = await gw.reclaimPendingEntries(
        redis,
        'aegis:stream:ticks',
        'gateway-ticks-group',
        'gateway-recovery-2',
        1000,
      );
      expect(reclaimed).toBe(1);
      expect(redis.ackCalls).toEqual([msgId]);
    }

    const tradeCount = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM trades WHERE order_id = $1',
      [orderId],
    );
    expect(Number(tradeCount.rows[0]?.cnt)).toBe(1);

    const pos = await db.query<{ inventory: string | number }>(
      'SELECT inventory FROM positions WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'GOVT-10Y'],
    );
    expect(Number(pos.rows[0]?.inventory)).toBe(10);
  });
});
