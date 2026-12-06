import { afterEach, describe, expect, it } from 'vitest';
import { computeModifiedDurationFromPrice } from '../../src/gateway/src/bond_math.js';
import { loadGatewayConfig } from '../../src/gateway/src/config.js';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import { InvariantValidator, type InvariantCheckContext } from '../../src/gateway/src/invariants.js';
import { RegretTracker } from '../../src/gateway/src/regret.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

function makeBaseFill(overrides?: Partial<FillProposal>): FillProposal {
  return {
    order_id: `tox-ord-${crypto.randomUUID()}`,
    trade_id: crypto.randomUUID(),
    seq: 1,
    symbol: 'GOVT-10Y',
    side: 'BUY',
    fill_price: 100.0,
    quantity: 10,
    mid_price_at_fill: 100.0,
    fair_value_at_fill: 100.0,
    counterparty_type: 'NOISE_FLOW',
    quote_age_ms: 15,
    snipe_score: 0,
    ts_ms: 100_000,
    ...overrides,
  };
}

function makeBaseCtx(overrides?: Partial<InvariantCheckContext>): InvariantCheckContext {
  return {
    runId: '11111111-1111-4111-8111-111111111111',
    positions: {},
    chaos: {
      latency_ms: 0,
      packet_loss_pct: 0,
      stale_quote_freeze: false,
      vol_multiplier: 1,
      predator_aggression: 1,
      blackout_active: false,
    },
    halted: false,
    totalEquityPnl: 0,
    peakEquityPnl: 0,
    rollingToxicFillRate: 0,
    settledSampleCount: 0,
    ...overrides,
  };
}

async function seedTradeForRegret(
  db: DbClient,
  gw: AegisGateway,
  regret: RegretTracker,
  fill: FillProposal,
  baselineMids: Record<string, number>,
): Promise<void> {
  await db.query(
    `INSERT INTO trades (
      trade_id, order_id, run_id, quote_id, seq, symbol, side, fill_price, quantity, notional,
      mid_price_at_fill, counterparty_type, quote_age_ms, inventory_after, realized_pnl, fill_time
    ) VALUES ($1,$2,$3,NULL,$4,$5,$6,$7,$8,$9,$10,$11,$12,10,0,$13)`,
    [
      fill.trade_id,
      fill.order_id ?? fill.trade_id,
      gw.getRunId(),
      fill.seq,
      fill.symbol,
      fill.side,
      fill.fill_price,
      fill.quantity,
      fill.fill_price * fill.quantity,
      fill.mid_price_at_fill,
      fill.counterparty_type === 'PREDATOR' ? 'PREDATOR' : 'NOISE_FLOW',
      fill.quote_age_ms,
      new Date(fill.ts_ms).toISOString(),
    ],
  );
  await db.query(
    `INSERT INTO regret_observations (trade_id, symbol, side, fill_price, quantity, status, fill_time)
     VALUES ($1,$2,$3,$4,$5,'PENDING',$6)`,
    [fill.trade_id, fill.symbol, fill.side, fill.fill_price, fill.quantity, new Date(fill.ts_ms).toISOString()],
  );
  regret.registerFill(fill, baselineMids);
}

describe('Phase 1 (AEGIS-P0-002): Label-Free Market-Observable Toxicity Classification & Enforcement', () => {
  const cleanups: Array<() => Promise<void>> = [];

  afterEach(async () => {
    while (cleanups.length > 0) {
      await cleanups.pop()!();
    }
  });

  it('blocks critical rolling toxicity (>= 45%) regardless of counterparty label (PREDATOR, NOISE_FLOW, or omitted)', () => {
    const v = new InvariantValidator({
      warnToxicFillRate: 0.25,
      maxToxicFillRate: 0.45,
      toxicMinSamples: 8,
    });

    for (const cp of ['PREDATOR', 'NOISE_FLOW', 'UNKNOWN_BOT', undefined] as const) {
      const res = v.evaluateFill(
        makeBaseFill({ counterparty_type: cp }),
        makeBaseCtx({ rollingToxicFillRate: 0.45, settledSampleCount: 8 }),
      );
      expect(res.allowed).toBe(false);
      expect(res.adaptiveSpreadMult).toBe(2.6);
      expect(res.violations.map((x) => x.rule_code)).toContain('MAX_TOXIC_FILL_RATE');
    }

    // Ordinary NOISE_FLOW below warn threshold passes at 1.0x
    const ok = v.evaluateFill(
      makeBaseFill({ counterparty_type: 'NOISE_FLOW' }),
      makeBaseCtx({ rollingToxicFillRate: 0.1, settledSampleCount: 15 }),
    );
    expect(ok.allowed).toBe(true);
    expect(ok.adaptiveSpreadMult).toBe(1.0);
  });

  it('fails closed on missing, stale, or NaN markout telemetry rather than failing open', () => {
    const v = new InvariantValidator();

    const stale = v.evaluateFill(
      makeBaseFill({ counterparty_type: 'NOISE_FLOW' }),
      makeBaseCtx({ rollingToxicFillRate: 0, settledSampleCount: 0, telemetryStale: true }),
    );
    expect(stale.allowed).toBe(false);
    expect(stale.adaptiveSpreadMult).toBe(2.6);
    expect(stale.violations.map((x) => x.rule_code)).toContain('MAX_TOXIC_FILL_RATE');

    const nanRate = v.evaluateFill(
      makeBaseFill(),
      makeBaseCtx({ rollingToxicFillRate: Number.NaN, settledSampleCount: 0 }),
    );
    expect(nanRate.allowed).toBe(false);
    expect(nanRate.violations.map((x) => x.rule_code)).toContain('MAX_TOXIC_FILL_RATE');
  });

  it('classifies unlabelled snipes toxic, spares broad market moves, profitable fills, and transient bounce noise, and recovers on rolling window rollover', async () => {
    const db = await createTestDb();
    const gw = new AegisGateway(db);
    cleanups.push(() => gw.close());
    await gw.initializeRun();

    const regret = new RegretTracker(1.5);
    const baseline = { 'GOVT-10Y': 100.0, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 };

    // 1. Profitable fill (+5 bps)
    const profFill = makeBaseFill({ seq: 1, counterparty_type: 'NOISE_FLOW', ts_ms: 1000 });
    await seedTradeForRegret(db, gw, regret, profFill, baseline);
    const profUpd = await regret.advanceWithTick(
      1500,
      { 'GOVT-10Y': 100.05, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 },
      db,
    );
    expect(profUpd.find((u) => u.trade_id === profFill.trade_id)?.is_toxic_fill).toBe(false);
    await regret.advanceWithTick(2000, { 'GOVT-10Y': 100.05, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);

    // 2. Losing fill caused by broad market movement (-10 bps across ALL bonds) -> NOT toxic
    const macroFill = makeBaseFill({ seq: 2, counterparty_type: 'NOISE_FLOW', ts_ms: 3000 });
    await seedTradeForRegret(db, gw, regret, macroFill, baseline);
    const macroUpd = await regret.advanceWithTick(
      3500,
      { 'GOVT-10Y': 99.90, 'CORP-AAA-5Y': 99.90, 'PSU-AAA-7Y': 99.90 },
      db,
    );
    expect(macroUpd.find((u) => u.trade_id === macroFill.trade_id)?.is_toxic_fill).toBe(false);
    await regret.advanceWithTick(4000, { 'GOVT-10Y': 99.90, 'CORP-AAA-5Y': 99.90, 'PSU-AAA-7Y': 99.90 }, db);

    // 3. Transient measurement noise (-2 bps at 500ms that snaps back +1 bps at 1000ms) -> cleared on settlement
    const noiseFill = makeBaseFill({ seq: 3, counterparty_type: 'NOISE_FLOW', ts_ms: 5000 });
    await seedTradeForRegret(db, gw, regret, noiseFill, baseline);
    await regret.advanceWithTick(5500, { 'GOVT-10Y': 99.98, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);
    const settledNoise = await regret.advanceWithTick(
      6000,
      { 'GOVT-10Y': 100.01, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 },
      db,
    );
    expect(settledNoise.find((u) => u.trade_id === noiseFill.trade_id)?.is_toxic_fill).toBe(false);

    // 4. Delayed markout observation (mid tick arrives at 800ms instead of 500ms) still settles cleanly
    const delayedFill = makeBaseFill({ seq: 4, counterparty_type: '', ts_ms: 7000 });
    await seedTradeForRegret(db, gw, regret, delayedFill, baseline);
    const delayedUpd = await regret.advanceWithTick(
      7800,
      { 'GOVT-10Y': 99.90, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 },
      db,
    );
    expect(delayedUpd.find((u) => u.trade_id === delayedFill.trade_id)?.is_toxic_fill).toBe(true);
    await regret.advanceWithTick(8000, { 'GOVT-10Y': 99.90, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);

    // 5. Missing markout past 1500ms marks ONLY that symbol stale until systemic or expired
    const freshRegret = new RegretTracker(1.5);
    const missingFill = makeBaseFill({ seq: 5, symbol: 'GOVT-10Y', counterparty_type: 'NOISE_FLOW', ts_ms: 10_000 });
    await seedTradeForRegret(db, gw, freshRegret, missingFill, baseline);
    const missingMetrics = freshRegret.getRollingMetrics(30, 12_000, 8);
    expect(missingMetrics.overdueUnsettledCount).toBe(1);
    expect(missingMetrics.staleSymbols).toEqual(['GOVT-10Y']);
    expect(missingMetrics.telemetryStale).toBe(false);

    // 5b. Orphan probe expires after 5000ms without perma-locking all symbols
    const expiredMetrics = freshRegret.getRollingMetrics(30, 16_000, 8);
    expect(expiredMetrics.overdueUnsettledCount).toBe(0);
    expect(expiredMetrics.expiredOrphanCount).toBe(1);
    expect(expiredMetrics.staleSymbols).toEqual([]);

    // 5c. Non-finite/NaN mid fails closed per-symbol and recovers once finite positive mid resumes
    await freshRegret.advanceWithTick(16_100, { 'GOVT-10Y': Number.NaN, 'CORP-AAA-5Y': 100.0 }, db);
    const nanSymMetrics = freshRegret.getRollingMetrics(30, 16_100, 8);
    expect(nanSymMetrics.staleSymbols).toContain('GOVT-10Y');
    expect(nanSymMetrics.staleSymbols).not.toContain('CORP-AAA-5Y');
    await freshRegret.advanceWithTick(16_200, { 'GOVT-10Y': 100.0, 'CORP-AAA-5Y': 100.0 }, db);
    expect(freshRegret.getRollingMetrics(30, 16_200, 8).staleSymbols).toEqual([]);

    // 6. Multiple unlabelled idiosyncratic toxic fills push rolling rate >= 45% -> blocks, then 30 healthy fills recover
    const recoveryRegret = new RegretTracker(1.5);
    let t = 20_000;
    for (let i = 0; i < 8; i += 1) {
      const f = makeBaseFill({ seq: 10 + i, counterparty_type: 'NOISE_FLOW', ts_ms: t });
      await seedTradeForRegret(db, gw, recoveryRegret, f, baseline);
      await recoveryRegret.advanceWithTick(t + 500, { 'GOVT-10Y': 99.90, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);
      await recoveryRegret.advanceWithTick(t + 1000, { 'GOVT-10Y': 99.90, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);
      t += 1200;
    }
    const peakMetrics = recoveryRegret.getRollingMetrics(30, t, 8);
    expect(peakMetrics.settledCount).toBe(8);
    expect(peakMetrics.toxicFillRate).toBe(1.0);

    // Now push 30 clean fills into rolling window -> old toxic fills expire
    for (let i = 0; i < 30; i += 1) {
      const f = makeBaseFill({ seq: 30 + i, counterparty_type: 'NOISE_FLOW', ts_ms: t });
      await seedTradeForRegret(db, gw, recoveryRegret, f, baseline);
      await recoveryRegret.advanceWithTick(t + 500, { 'GOVT-10Y': 100.03, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);
      await recoveryRegret.advanceWithTick(t + 1000, { 'GOVT-10Y': 100.03, 'CORP-AAA-5Y': 100.0, 'PSU-AAA-7Y': 100.0 }, db);
      t += 1200;
    }
    const recovered = recoveryRegret.getRollingMetrics(30, t, 8);
    expect(recovered.settledCount).toBe(30);
    expect(recovered.toxicFillRate).toBe(0);
  });

  it('orders rolling window strictly by fillTsMs DESC even with out-of-order settlement and normalizes parallel yield curve shifts across 2Y-15Y bonds', async () => {
    const db = await createTestDb();
    const gw = new AegisGateway(db);
    cleanups.push(() => gw.close());
    await gw.initializeRun();

    const cfg = loadGatewayConfig();
    const regret = new RegretTracker(1.5);
    regret.setInstruments(cfg.instruments);

    // Parallel +10 bps upward yield shock across 2Y..15Y -> prices fall proportionally to modified duration
    const baseMids: Record<string, number> = {};
    const shockedMids: Record<string, number> = {};
    for (const [sym, inst] of Object.entries(cfg.instruments)) {
      baseMids[sym] = inst.refPrice;
      const modDur = computeModifiedDurationFromPrice(inst.refPrice, inst);
      // dP / P = -ModDur * 0.0010 (+10 bps parallel rate move)
      shockedMids[sym] = Number((inst.refPrice * (1 - modDur * 0.0010)).toFixed(4));
    }

    const macroIds: string[] = [];
    for (const sym of Object.keys(cfg.instruments)) {
      const f = makeBaseFill({
        symbol: sym,
        side: 'BUY',
        fill_price: baseMids[sym],
        mid_price_at_fill: baseMids[sym],
        counterparty_type: 'NOISE_FLOW',
        ts_ms: 50_000,
      });
      macroIds.push(f.trade_id);
      await seedTradeForRegret(db, gw, regret, f, baseMids);
    }
    const upd500 = await regret.advanceWithTick(50_500, shockedMids, db);
    const upd1000 = await regret.advanceWithTick(51_000, shockedMids, db);
    const settledMap = new Map([...upd500, ...upd1000].map((u) => [u.trade_id, u]));
    // 0/6 false toxic under parallel yield curve shift
    for (const tid of macroIds) {
      expect(settledMap.get(tid)?.is_toxic_fill).toBe(false);
    }

    // Strict fillTsMs DESC ordering recovery check
    const orderRegret = new RegretTracker(1.5);
    for (let i = 0; i < 30; i += 1) {
      const f = makeBaseFill({
        symbol: 'GOVT-2Y',
        seq: 100 + i,
        fill_price: 100,
        mid_price_at_fill: 100,
        ts_ms: 100_000 + i * 100,
      });
      await seedTradeForRegret(db, gw, orderRegret, f, { 'GOVT-2Y': 100 });
    }
    // Older toxic fills settled AFTER newer healthy fills must NOT pollute newest 30 once 30 newer fills exist
    await orderRegret.advanceWithTick(104_000, { 'GOVT-2Y': 99.90 }, db);
    expect(orderRegret.getRollingMetrics(30, 104_000, 8).toxicFillRate).toBe(1.0);

    for (let i = 0; i < 30; i += 1) {
      const f = makeBaseFill({
        symbol: 'GOVT-2Y',
        seq: 200 + i,
        fill_price: 100,
        mid_price_at_fill: 100,
        ts_ms: 200_000 + i * 100,
      });
      await seedTradeForRegret(db, gw, orderRegret, f, { 'GOVT-2Y': 100 });
    }
    await orderRegret.advanceWithTick(204_000, { 'GOVT-2Y': 100.05 }, db);
    const newest30 = orderRegret.getRollingMetrics(30, 204_000, 8);
    expect(newest30.settledCount).toBe(30);
    expect(newest30.toxicFillRate).toBe(0);
  });
});
