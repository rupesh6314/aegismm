import { describe, expect, it } from 'vitest';
import { ConfigValidationError, loadGatewayConfig } from '../../src/gateway/src/config.js';
import { InvariantValidator, type InvariantCheckContext } from '../../src/gateway/src/invariants.js';
import type { FillProposal } from '../../src/gateway/src/types.js';

function baseFill(overrides?: Partial<FillProposal>): FillProposal {
  return {
    order_id: 'ord-base-1',
    trade_id: '88888888-8888-4888-8888-888888888888',
    seq: 1,
    symbol: 'GOVT-10Y',
    side: 'BUY',
    fill_price: 100.0,
    quantity: 10,
    mid_price_at_fill: 100.0,
    fair_value_at_fill: 100.0,
    fill_ytm_pct: 7.18,
    mid_ytm_pct: 7.18,
    counterparty_type: 'NOISE_FLOW',
    quote_age_ms: 20,
    snipe_score: 0,
    ts_ms: Date.UTC(2026, 0, 1, 10, 0, 0),
    ...overrides,
  };
}

function baseCtx(overrides?: Partial<InvariantCheckContext>): InvariantCheckContext {
  return {
    runId: '99999999-9999-4999-8999-999999999999',
    positions: {},
    chaos: {
      latency_ms: 0,
      packet_loss_pct: 0,
      stale_quote_freeze: false,
      vol_multiplier: 1.0,
      predator_aggression: 1.0,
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

describe('Phase 2: Config Validation & All 8 Invariants (Pass + Reject)', () => {
  it('loads valid config from environment and fails fast on invalid startup values', () => {
    const cfg = loadGatewayConfig({
      PORT: '8095',
      AEGIS_MAX_QUOTE_AGE_MS: '750',
      AEGIS_FAT_FINGER_MODE: 'yield_bps',
      AEGIS_MAX_YIELD_BAND_BPS: '35',
      AEGIS_BLACKOUT_UTC_WINDOWS: '09:15-09:20,15:25-15:30',
    });
    expect(cfg.port).toBe(8095);
    expect(cfg.policy.maxQuoteAgeMs).toBe(750);
    expect(cfg.policy.fatFingerMode).toBe('yield_bps');
    expect(cfg.policy.maxYieldBandBps).toBe(35);
    expect(cfg.policy.blackoutUtcWindows.length).toBe(2);

    expect(() => loadGatewayConfig({ AEGIS_MAX_QUOTE_AGE_MS: '-10' })).toThrow(ConfigValidationError);
    expect(() => loadGatewayConfig({ AEGIS_FAT_FINGER_MODE: 'invalid' })).toThrow(ConfigValidationError);
    expect(() =>
      loadGatewayConfig({ AEGIS_WARN_TOXIC_FILL_RATE: '0.6', AEGIS_MAX_TOXIC_FILL_RATE: '0.4' }),
    ).toThrow(ConfigValidationError);
    expect(() => loadGatewayConfig({ AEGIS_BLACKOUT_UTC_WINDOWS: '25:99-26:00' })).toThrow(
      ConfigValidationError,
    );
    expect(() => loadGatewayConfig({ AEGIS_INITIAL_CAPITAL: '0' })).toThrow(ConfigValidationError);
  });

  it('1. KILL_SWITCH_ACTIVE: passes when active=false, rejects when halted=true', () => {
    const v = new InvariantValidator();
    expect(v.evaluateFill(baseFill(), baseCtx({ halted: false })).allowed).toBe(true);

    const rej = v.evaluateFill(baseFill(), baseCtx({ halted: true }));
    expect(rej.allowed).toBe(false);
    expect(rej.violations.map((x) => x.rule_code)).toContain('KILL_SWITCH_ACTIVE');
  });

  it.each([100, 500, 1000])(
    '2. STALE_QUOTE_TTL (parametrized TTL=%dms): passes at <= TTL, rejects at > TTL',
    (ttlMs) => {
      const v = new InvariantValidator({ maxQuoteAgeMs: ttlMs });

      const passRes = v.evaluateFill(baseFill({ quote_age_ms: ttlMs }), baseCtx());
      expect(passRes.allowed).toBe(true);

      const failRes = v.evaluateFill(baseFill({ quote_age_ms: ttlMs + 1 }), baseCtx());
      expect(failRes.allowed).toBe(false);
      expect(failRes.violations.map((x) => x.rule_code)).toContain('STALE_QUOTE_TTL');
    },
  );

  it('3. MAX_INVENTORY_PER_ASSET: passes within cap, rejects above cap (unless risk-reducing)', () => {
    const v = new InvariantValidator({ maxInventoryBySymbol: { 'GOVT-10Y': 25 } });

    const passRes = v.evaluateFill(baseFill({ quantity: 25, side: 'BUY' }), baseCtx());
    expect(passRes.allowed).toBe(true);

    const failRes = v.evaluateFill(baseFill({ quantity: 26, side: 'BUY' }), baseCtx());
    expect(failRes.allowed).toBe(false);
    expect(failRes.violations.map((x) => x.rule_code)).toContain('MAX_INVENTORY_PER_ASSET');
  });

  it('4. MAX_NOTIONAL_EXPOSURE: passes within notional cap, rejects above notional cap', () => {
    const v = new InvariantValidator({ maxNotionalExposure: 1500 });

    const passRes = v.evaluateFill(baseFill({ quantity: 15, fill_price: 100 }), baseCtx());
    expect(passRes.allowed).toBe(true);

    const failRes = v.evaluateFill(baseFill({ quantity: 16, fill_price: 100 }), baseCtx());
    expect(failRes.allowed).toBe(false);
    expect(failRes.violations.map((x) => x.rule_code)).toContain('MAX_NOTIONAL_EXPOSURE');
  });

  it('5. MAX_DRAWDOWN_KILL_SWITCH: passes within 15% drawdown, triggers kill switch above 15%', () => {
    const v = new InvariantValidator({ initialCapital: 10000, maxDrawdownPct: 0.15 });

    const passRes = v.evaluateFill(baseFill(), baseCtx({ totalEquityPnl: -1400, peakEquityPnl: 0 }));
    expect(passRes.allowed).toBe(true);
    expect(passRes.triggerKillSwitch).toBe(false);

    const failRes = v.evaluateFill(baseFill(), baseCtx({ totalEquityPnl: -1600, peakEquityPnl: 0 }));
    expect(failRes.allowed).toBe(false);
    expect(failRes.triggerKillSwitch).toBe(true);
    expect(failRes.violations.map((x) => x.rule_code)).toContain('MAX_DRAWDOWN_KILL_SWITCH');
  });

  it.each([0.01, 0.05, 0.1])(
    '6a. FAT_FINGER_PRICE_BAND (price_pct=%f): passes inside band, rejects outside band',
    (bandPct) => {
      const v = new InvariantValidator({ fatFingerMode: 'price_pct', maxPriceBandPct: bandPct });

      const insidePrice = 100 * (1 + bandPct * 0.5);
      expect(v.evaluateFill(baseFill({ fill_price: insidePrice }), baseCtx()).allowed).toBe(true);

      const outsidePrice = 100 * (1 + bandPct + 0.005);
      const failRes = v.evaluateFill(baseFill({ fill_price: outsidePrice }), baseCtx());
      expect(failRes.allowed).toBe(false);
      expect(failRes.violations.map((x) => x.rule_code)).toContain('FAT_FINGER_PRICE_BAND');
    },
  );

  it.each([15, 50, 100])(
    '6b. FAT_FINGER_PRICE_BAND (yield_bps=%dbps): passes inside yield band, rejects outside yield band (authoritative Gateway yield)',
    (bandBps) => {
      const v = new InvariantValidator({ fatFingerMode: 'yield_bps', maxYieldBandBps: bandBps });

      // GOVT-10Y unit DV01 is ~0.0705 per 1bp; vary fill_price so authoritative Newton-Raphson yield moves inside vs outside bandBps
      const insidePrice = Number((100.0 - 0.0705 * (bandBps * 0.4)).toFixed(4));
      expect(
        v.evaluateFill(baseFill({ fill_price: insidePrice, mid_price_at_fill: 100.0 }), baseCtx())
          .allowed,
      ).toBe(true);

      const outsidePrice = Number((100.0 - 0.0705 * (bandBps + 12)).toFixed(4));
      const failRes = v.evaluateFill(
        baseFill({ fill_price: outsidePrice, mid_price_at_fill: 100.0 }),
        baseCtx(),
      );
      expect(failRes.allowed).toBe(false);
      expect(failRes.violations.map((x) => x.rule_code)).toContain('FAT_FINGER_PRICE_BAND');
    },
  );

  it('7. MARKET_BLACKOUT_WINDOW: passes outside blackout, rejects during chaos blackout or UTC window', () => {
    const v = new InvariantValidator({
      blackoutUtcWindows: [{ startUtcHHMM: '15:25', endUtcHHMM: '15:30' }],
    });

    const openTime = new Date(Date.UTC(2026, 0, 1, 12, 0, 0));
    expect(v.evaluateFill(baseFill(), baseCtx({ nowUtc: openTime })).allowed).toBe(true);

    const blackoutTime = new Date(Date.UTC(2026, 0, 1, 15, 27, 0));
    const utcRej = v.evaluateFill(baseFill(), baseCtx({ nowUtc: blackoutTime }));
    expect(utcRej.allowed).toBe(false);
    expect(utcRej.violations.map((x) => x.rule_code)).toContain('MARKET_BLACKOUT_WINDOW');

    const chaosRej = v.evaluateFill(
      baseFill(),
      baseCtx({
        nowUtc: openTime,
        chaos: {
          latency_ms: 0,
          packet_loss_pct: 0,
          stale_quote_freeze: false,
          vol_multiplier: 1,
          predator_aggression: 1,
          blackout_active: true,
        },
      }),
    );
    expect(chaosRej.allowed).toBe(false);
    expect(chaosRej.violations.map((x) => x.rule_code)).toContain('MARKET_BLACKOUT_WINDOW');
  });

  it('8. MAX_TOXIC_FILL_RATE: passes normal flow, widens spread at warn, rejects PREDATOR at critical', () => {
    const v = new InvariantValidator({
      warnToxicFillRate: 0.25,
      maxToxicFillRate: 0.45,
      toxicMinSamples: 8,
      warnSpreadMult: 1.65,
      critSpreadMult: 2.6,
    });

    const normal = v.evaluateFill(
      baseFill({ counterparty_type: 'PREDATOR' }),
      baseCtx({ rollingToxicFillRate: 0.1, settledSampleCount: 15 }),
    );
    expect(normal.allowed).toBe(true);
    expect(normal.adaptiveSpreadMult).toBe(1.0);

    const warned = v.evaluateFill(
      baseFill({ counterparty_type: 'PREDATOR' }),
      baseCtx({ rollingToxicFillRate: 0.3, settledSampleCount: 15 }),
    );
    expect(warned.allowed).toBe(true);
    expect(warned.adaptiveSpreadMult).toBe(1.65);

    const blocked = v.evaluateFill(
      baseFill({ counterparty_type: 'PREDATOR' }),
      baseCtx({ rollingToxicFillRate: 0.5, settledSampleCount: 15 }),
    );
    expect(blocked.allowed).toBe(false);
    expect(blocked.adaptiveSpreadMult).toBe(2.6);
    expect(blocked.violations.map((x) => x.rule_code)).toContain('MAX_TOXIC_FILL_RATE');
  });
});
