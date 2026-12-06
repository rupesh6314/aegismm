import { afterEach, describe, expect, it } from 'vitest';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Scenario B: Latency Attack (2000ms Delay)', () => {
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

  it('rejects trades delayed by 2000ms via STALE_QUOTE_TTL and logs a violation in PostgreSQL', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db);
    await gw.initializeRun();

    const delayedFill: FillProposal = {
      order_id: 'latency-attack-2000ms-001',
      trade_id: '33333333-3333-4333-8333-333333333333',
      seq: 42,
      symbol: 'CORP-AAA-5Y',
      side: 'SELL',
      fill_price: 101.25,
      quantity: 10,
      mid_price_at_fill: 101.25,
      fair_value_at_fill: 101.4,
      counterparty_type: 'PREDATOR',
      quote_age_ms: 2000,
      snipe_score: 0.96,
      ts_ms: 5000,
    };

    const result = await gw.submitFillAtomic(delayedFill);
    expect(result.accepted).toBe(false);
    expect(result.violations.map((v) => v.rule_code)).toContain('STALE_QUOTE_TTL');

    const violationRows = await db.query<{
      rule_code: string;
      metric_value: string;
      threshold_value: string;
      action_taken: string;
    }>(
      'SELECT rule_code, metric_value, threshold_value, action_taken FROM invariant_violations WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(violationRows.rows.length).toBeGreaterThanOrEqual(1);
    const staleRow = violationRows.rows.find((r) => r.rule_code === 'STALE_QUOTE_TTL');
    expect(staleRow).toBeDefined();
    expect(Number(staleRow?.metric_value)).toBe(2000);
    expect(Number(staleRow?.threshold_value)).toBe(500);
    expect(staleRow?.action_taken).toBe('REJECT_TRADE');

    const posRows = await db.query<{ inventory: number }>(
      'SELECT inventory FROM positions WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'CORP-AAA-5Y'],
    );
    expect(Number(posRows.rows[0]?.inventory)).toBe(0);
  });
});
