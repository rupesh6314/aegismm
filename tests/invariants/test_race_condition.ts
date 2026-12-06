import { v4 as uuidv4 } from 'uuid';
import { afterEach, describe, expect, it } from 'vitest';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Scenario C: Race Condition (50 Simultaneous Buy Orders)', () => {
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

  it('serializes 50 parallel buy orders across DB connections with FOR UPDATE locking so exactly 1 succeeds and 49 are rejected with zero double-allocation', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: {
        maxInventoryBySymbol: {
          'GOVT-10Y': 10,
        },
      },
    });
    await gw.initializeRun();

    const orders: FillProposal[] = Array.from({ length: 50 }, (_, idx) => {
      const id = uuidv4();
      return {
        order_id: `race-${id}`,
        trade_id: id,
        seq: idx + 1,
        symbol: 'GOVT-10Y',
        side: 'BUY',
        fill_price: 100.0,
        quantity: 10,
        mid_price_at_fill: 100.0,
        fair_value_at_fill: 100.0,
        counterparty_type: 'NOISE_FLOW',
        quote_age_ms: 12,
        snipe_score: 0,
        ts_ms: 10000 + idx,
      };
    });

    // Pre-warm 50 separate DB pool connections simultaneously so all 50 orders race at T=0 without cold TCP handshake skew
    if (process.env.AEGIS_TEST_INFRA === 'real') {
      await Promise.all(
        Array.from({ length: 50 }, () =>
          db!.withTransaction(async (tx) => {
            await tx.query('SELECT pg_sleep(0.05)');
          }),
        ),
      );
    }

    // Fires 50 parallel promises (on real Postgres, pg.Pool executes across 50 warm connections)
    const results = await Promise.all(orders.map((order) => gw!.submitFillAtomic(order)));

    const accepted = results.filter((r) => r.accepted);
    const rejected = results.filter((r) => !r.accepted);

    expect(accepted.length).toBe(1);
    expect(rejected.length).toBe(49);
    for (const rej of rejected) {
      expect(rej.violations.map((v) => v.rule_code)).toContain('MAX_INVENTORY_PER_ASSET');
    }

    const tradeCount = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM trades WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'GOVT-10Y'],
    );
    expect(Number(tradeCount.rows[0]?.cnt)).toBe(1);

    const posRow = await db.query<{ inventory: string | number }>(
      'SELECT inventory FROM positions WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'GOVT-10Y'],
    );
    expect(Number(posRow.rows[0]?.inventory)).toBe(10);
  });

  it('prevents cross-symbol write skew under 6-instrument parallel buys against MAX_NOTIONAL_EXPOSURE', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: {
        maxNotionalExposure: 2500,
        maxInventoryBySymbol: {
          'GOVT-2Y': 250,
          'NBFC-AA-3Y': 100,
          'CORP-AAA-5Y': 150,
          'PSU-AAA-7Y': 150,
          'GOVT-10Y': 200,
          'INFRA-15Y': 120,
        },
      },
    });
    await gw.initializeRun();

    const syms = ['GOVT-2Y', 'NBFC-AA-3Y', 'CORP-AAA-5Y', 'PSU-AAA-7Y', 'GOVT-10Y', 'INFRA-15Y'];
    const orders: FillProposal[] = Array.from({ length: 48 }, (_, idx) => {
      const id = uuidv4();
      const sym = syms[idx % syms.length]!;
      return {
        order_id: `cross-race-${id}`,
        trade_id: id,
        seq: idx + 1,
        symbol: sym,
        side: 'BUY',
        fill_price: 100.0,
        quantity: 10, // $1000 notional per fill; cap = $2500 -> at most 2 fills accepted across all 6 symbols
        mid_price_at_fill: 100.0,
        fair_value_at_fill: 100.0,
        counterparty_type: 'NOISE_FLOW',
        quote_age_ms: 10,
        snipe_score: 0,
        ts_ms: 20000 + idx,
      };
    });

    if (process.env.AEGIS_TEST_INFRA === 'real') {
      await Promise.all(
        Array.from({ length: 48 }, () =>
          db!.withTransaction(async (tx) => {
            await tx.query('SELECT pg_sleep(0.03)');
          }),
        ),
      );
    }

    const results = await Promise.all(orders.map((o) => gw!.submitFillAtomic(o)));
    const accepted = results.filter((r) => r.accepted);
    const rejected = results.filter((r) => !r.accepted);

    expect(accepted.length).toBeLessThanOrEqual(2);
    expect(accepted.length).toBeGreaterThanOrEqual(1);
    expect(rejected.length).toBe(48 - accepted.length);
    for (const rej of rejected) {
      expect(rej.violations.map((v) => v.rule_code)).toContain('MAX_NOTIONAL_EXPOSURE');
    }

    const runRow = await db.query<{ gross_notional: string | number }>(
      'SELECT gross_notional FROM engine_runs WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(Number(runRow.rows[0]?.gross_notional ?? 0)).toBeLessThanOrEqual(2500);
  });
});
