import { describe, expect, it } from 'vitest';
import { computeAccruedInterest, solveYtmPctFromPrice } from '../../src/gateway/src/bond_math.js';
import { InvariantValidator } from '../../src/gateway/src/invariants.js';
import { computeMarkoutBps } from '../../src/gateway/src/regret.js';
import type { FillProposal } from '../../src/gateway/src/types.js';

describe('Unit: 8 Fail-Closed Invariants & Markout Math', () => {
  it('enforces FAT_FINGER_PRICE_BAND (>5%), MARKET_BLACKOUT_WINDOW, MAX_NOTIONAL_EXPOSURE, and MAX_TOXIC_FILL_RATE', () => {
    const validator = new InvariantValidator({
      maxNotionalExposure: 5000,
      maxPriceBandPct: 0.05,
      maxToxicFillRate: 0.45,
    });

    const fill: FillProposal = {
      trade_id: '44444444-4444-4444-8444-444444444444',
      seq: 1,
      symbol: 'NBFC-AA-3Y',
      side: 'BUY',
      fill_price: 106.5, // +6.5% deviation from mid=100.0 (> 5% band)
      quantity: 60, // 60 * 106.5 = $6,390 > $5,000 cap
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'PREDATOR',
      quote_age_ms: 20,
      snipe_score: 0.9,
      ts_ms: 1000,
    };

    const res = validator.evaluateFill(fill, {
      runId: '55555555-5555-4555-8555-555555555555',
      positions: {},
      chaos: {
        latency_ms: 0,
        packet_loss_pct: 0,
        stale_quote_freeze: false,
        vol_multiplier: 1,
        predator_aggression: 1,
        blackout_active: true,
      },
      halted: false,
      totalEquityPnl: 0,
      peakEquityPnl: 0,
      rollingToxicFillRate: 0.55,
      settledSampleCount: 12,
    });

    expect(res.allowed).toBe(false);
    expect(res.adaptiveSpreadMult).toBeGreaterThan(2.0);
    const rules = res.violations.map((v) => v.rule_code);
    expect(rules).toContain('FAT_FINGER_PRICE_BAND');
    expect(rules).toContain('MAX_NOTIONAL_EXPOSURE');
    expect(rules).toContain('MARKET_BLACKOUT_WINDOW');
    expect(rules).toContain('MAX_TOXIC_FILL_RATE');
  });

  it('computes signed counterfactual markout bps accurately', () => {
    expect(computeMarkoutBps('BUY', 100.0, 99.90)).toBeCloseTo(-10.0, 2);
    expect(computeMarkoutBps('SELL', 100.0, 100.08)).toBeCloseTo(-8.0, 2);
    expect(computeMarkoutBps('BUY', 100.0, 100.05)).toBeCloseTo(5.0, 2);
  });

  it('computes ACT/ACT, ACT/365, and 30/360 accrued interest and stub-period YTM consistently', () => {
    const accr365 = computeAccruedInterest(0.0915, 100, 2, 'ACT/365', 90);
    const accr30 = computeAccruedInterest(0.0915, 100, 2, '30/360', 90);
    const accrAct = computeAccruedInterest(0.0915, 100, 2, 'ACT/ACT', 90, 182);
    expect(accr365).toBeCloseTo(100 * 0.0915 * (90 / 365), 6);
    expect(accr30).toBeCloseTo(100 * 0.0915 * (90 / 360), 6);
    expect(accr30).toBeGreaterThan(accrAct);
    expect(accrAct).toBeGreaterThan(accr365);

    const resetYtm = solveYtmPctFromPrice(100.0, {
      couponBps: 718,
      maturityYears: 10,
      frequency: 2,
      dayCount: 'ACT/ACT',
      faceValue: 100,
    });
    expect(resetYtm).toBeCloseTo(7.1798, 2);

    const stubYtm = solveYtmPctFromPrice(
      99.6,
      { couponBps: 915, maturityYears: 3, frequency: 2, dayCount: 'ACT/365', faceValue: 100 },
      1e-9,
      50,
      90,
    );
    expect(stubYtm).toBeGreaterThan(5.0);
    expect(stubYtm).toBeLessThan(15.0);
  });
});
