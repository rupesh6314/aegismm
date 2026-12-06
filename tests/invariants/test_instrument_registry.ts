import { v4 as uuidv4 } from 'uuid';
import { afterEach, describe, expect, it } from 'vitest';
import {
  computeUnitDv01FromPrice,
  solveYtmPctFromPrice,
} from '../../src/gateway/src/bond_math.js';
import { DEFAULT_INSTRUMENT_REGISTRY } from '../../src/gateway/src/config.js';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Phase 2.6-B: Per-Instrument Bond Registry & Fail-Closed Unknown Instrument', () => {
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

  it('rejects any unknown symbol fail-closed with UNKNOWN_INSTRUMENT and logs a violation', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db);
    await gw.initializeRun();

    const fill: FillProposal = {
      order_id: `unknown-sym-${uuidv4()}`,
      trade_id: uuidv4(),
      seq: 1,
      symbol: 'UNKNOWN-30Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 5,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 1000,
    };

    const res = await gw.submitFillAtomic(fill);
    expect(res.accepted).toBe(false);
    expect(res.deduplicated).toBe(false);
    expect(res.violations.map((v) => v.rule_code)).toContain('UNKNOWN_INSTRUMENT');

    const violRows = await db.query<{ rule_code: string }>(
      'SELECT rule_code FROM invariant_violations WHERE run_id = $1 AND symbol = $2',
      [gw.getRunId(), 'UNKNOWN-30Y'],
    );
    expect(violRows.rows.map((r) => r.rule_code)).toContain('UNKNOWN_INSTRUMENT');

    const tradeRows = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM trades WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(Number(tradeRows.rows[0]?.cnt)).toBe(0);
  });

  it('loads at least 5 instruments across distinct tenors and differentiates 2Y vs 10Y yield band and DV01', async () => {
    const symbols = Object.keys(DEFAULT_INSTRUMENT_REGISTRY);
    expect(symbols.length).toBeGreaterThanOrEqual(5);

    const bond2y = DEFAULT_INSTRUMENT_REGISTRY['GOVT-2Y']!;
    const bond10y = DEFAULT_INSTRUMENT_REGISTRY['GOVT-10Y']!;
    expect(bond2y.maturityYears).toBe(2.0);
    expect(bond10y.maturityYears).toBe(10.0);

    const dv01_2y = computeUnitDv01FromPrice(100.0, bond2y);
    const dv01_10y = computeUnitDv01FromPrice(100.0, bond10y);
    // 10Y duration (~7.1y) must have >3x the DV01 of 2Y (~1.85y)
    expect(dv01_10y).toBeGreaterThan(dv01_2y * 3.0);

    const ytm2yAt99 = solveYtmPctFromPrice(99.0, bond2y);
    const ytm2yAt100 = solveYtmPctFromPrice(100.0, bond2y);
    const ytm10yAt99 = solveYtmPctFromPrice(99.0, bond10y);
    const ytm10yAt100 = solveYtmPctFromPrice(100.0, bond10y);

    const bpsJump2y = Math.abs(ytm2yAt99 - ytm2yAt100) * 100.0;
    const bpsJump10y = Math.abs(ytm10yAt99 - ytm10yAt100) * 100.0;
    expect(bpsJump2y).toBeGreaterThan(50.0);
    expect(bpsJump10y).toBeLessThan(20.0);

    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: {
        fatFingerMode: 'yield_bps',
        maxYieldBandBps: 50,
      },
    });
    await gw.initializeRun();

    // Identical $1.00 drop (100 -> 99): exceeds 50 bps on 2Y (~54 bps) -> REJECTED
    const fill2y: FillProposal = {
      order_id: `yield-2y-${uuidv4()}`,
      trade_id: uuidv4(),
      seq: 1,
      symbol: 'GOVT-2Y',
      side: 'BUY',
      fill_price: 99.0,
      quantity: 10,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 1000,
    };

    const res2y = await gw.submitFillAtomic(fill2y);
    expect(res2y.accepted).toBe(false);
    expect(res2y.violations.map((v) => v.rule_code)).toContain('FAT_FINGER_PRICE_BAND');

    // Same $1.00 drop on 10Y (~14 bps) -> ACCEPTED
    const fill10y: FillProposal = {
      order_id: `yield-10y-${uuidv4()}`,
      trade_id: uuidv4(),
      seq: 2,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 99.0,
      quantity: 10,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 1001,
    };

    const res10y = await gw.submitFillAtomic(fill10y);
    expect(res10y.accepted).toBe(true);
    expect(res10y.violations.length).toBe(0);
  });
});
