import { v4 as uuidv4 } from 'uuid';
import { afterEach, describe, expect, it } from 'vitest';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Phase 2.6-A: Concurrent Duplicate Order Idempotency (50 Pooled Connections)', () => {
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

  it('applies exactly 1 of 50 simultaneous submissions of the same order_id with deduplicated=true for the other 49, single position mutation, and zero violations', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: {
        maxInventoryBySymbol: {
          'GOVT-10Y': 500,
        },
      },
    });
    await gw.initializeRun();

    const sharedOrderId = `concurrent-dup-${uuidv4()}`;
    const fill: FillProposal = {
      order_id: sharedOrderId,
      trade_id: uuidv4(),
      seq: 1,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 5,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 20000,
    };

    // Pre-warm 50 separate DB connections in real Postgres mode so all 50 transactions contend simultaneously
    if (process.env.AEGIS_TEST_INFRA === 'real') {
      await Promise.all(
        Array.from({ length: 50 }, () =>
          db!.withTransaction(async (tx) => {
            await tx.query('SELECT pg_sleep(0.05)');
          }),
        ),
      );
    }

    const results = await Promise.all(
      Array.from({ length: 50 }, () => gw!.submitFillAtomic({ ...fill })),
    );

    const primaryApplied = results.filter((r) => r.accepted && !r.deduplicated);
    const deduplicatedReplies = results.filter((r) => r.accepted && r.deduplicated);
    const rejectedReplies = results.filter((r) => !r.accepted);

    expect(rejectedReplies.length).toBe(0);
    expect(primaryApplied.length).toBe(1);
    expect(deduplicatedReplies.length).toBe(49);

    for (const res of results) {
      expect(res.inventoryAfter).toBe(5);
      expect(res.violations.length).toBe(0);
    }

    const tradeCount = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM trades WHERE run_id = $1 AND order_id = $2',
      [gw.getRunId(), sharedOrderId],
    );
    expect(Number(tradeCount.rows[0]?.cnt)).toBe(1);

    const posRow = await db.query<{ inventory: string | number }>(
      'SELECT inventory FROM positions WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'GOVT-10Y'],
    );
    expect(Number(posRow.rows[0]?.inventory)).toBe(5);

    const violCount = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM invariant_violations WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(Number(violCount.rows[0]?.cnt)).toBe(0);
  });
});
