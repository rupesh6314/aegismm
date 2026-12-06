import { v4 as uuidv4 } from 'uuid';
import { solveYtmPctFromPrice, type BondTerms } from './bond_math.js';
import { DEFAULT_INSTRUMENT_REGISTRY, DEFAULT_POLICY_CONFIG, validatePolicyConfig } from './config.js';
import type {
  ActionTaken,
  ChaosConfig,
  FillProposal,
  InstrumentRegistryEntry,
  InvariantPolicyConfig,
  InvariantRuleCode,
  PositionState,
  Severity,
  ViolationRecord,
} from './types.js';

export { DEFAULT_POLICY_CONFIG };

export interface InvariantCheckContext {
  runId: string;
  positions: Record<string, PositionState>;
  chaos: ChaosConfig;
  halted: boolean;
  totalEquityPnl: number;
  peakEquityPnl: number;
  rollingToxicFillRate: number;
  settledSampleCount: number;
  telemetryStale?: boolean;
  symbolTelemetryStale?: boolean;
  externalGrossNotional?: number;
  instrumentRegistry?: Record<string, InstrumentRegistryEntry>;
  bondTermsBySymbol?: Record<string, BondTerms>;
  nowUtc?: Date;
  gatewayNowMs?: number;
  ingressNowMs?: number;
}

export interface InvariantEvaluationResult {
  allowed: boolean;
  triggerKillSwitch: boolean;
  adaptiveSpreadMult: number;
  violations: ViolationRecord[];
}

function isWithinUtcBlackout(
  nowUtc: Date,
  windows: Array<{ startUtcHHMM: string; endUtcHHMM: string }>,
): boolean {
  if (windows.length === 0) return false;
  const hh = String(nowUtc.getUTCHours()).padStart(2, '0');
  const mm = String(nowUtc.getUTCMinutes()).padStart(2, '0');
  const hhmm = `${hh}:${mm}`;
  return windows.some((w) => hhmm >= w.startUtcHHMM && hhmm <= w.endUtcHHMM);
}

export class InvariantValidator {
  public config: InvariantPolicyConfig;

  constructor(config?: Partial<InvariantPolicyConfig>) {
    this.config = validatePolicyConfig({
      ...DEFAULT_POLICY_CONFIG,
      ...config,
      maxInventoryBySymbol: {
        ...DEFAULT_POLICY_CONFIG.maxInventoryBySymbol,
        ...(config?.maxInventoryBySymbol ?? {}),
      },
      blackoutUtcWindows: config?.blackoutUtcWindows ?? DEFAULT_POLICY_CONFIG.blackoutUtcWindows,
    });
  }

  public updateConfig(patch: Partial<InvariantPolicyConfig>): InvariantPolicyConfig {
    this.config = validatePolicyConfig({
      ...this.config,
      ...patch,
      maxInventoryBySymbol: {
        ...this.config.maxInventoryBySymbol,
        ...(patch.maxInventoryBySymbol ?? {}),
      },
      blackoutUtcWindows: patch.blackoutUtcWindows ?? this.config.blackoutUtcWindows,
    });
    return this.config;
  }

  /**
   * Fail-closed pre-trade validation against all 8 config-driven invariants.
   */
  public evaluateFill(fill: FillProposal, ctx: InvariantCheckContext): InvariantEvaluationResult {
    const violations: ViolationRecord[] = [];
    let allowed = true;
    let triggerKillSwitch = false;
    let adaptiveSpreadMult = 1.0;

    const record = (
      ruleCode: InvariantRuleCode,
      severity: Severity,
      metricValue: number,
      thresholdValue: number,
      actionTaken: ActionTaken,
      details: Record<string, string | number | boolean | null> = {},
    ): void => {
      const safeMetric = Number.isFinite(metricValue) ? Number(metricValue.toFixed(6)) : 0;
      const safeThresh = Number.isFinite(thresholdValue) ? Number(thresholdValue.toFixed(6)) : 0;
      violations.push({
        violation_id: uuidv4(),
        run_id: ctx.runId,
        rule_code: ruleCode,
        severity,
        symbol: typeof fill.symbol === 'string' && fill.symbol.trim() ? fill.symbol : 'INVALID',
        proposed_side: fill.side === 'BUY' || fill.side === 'SELL' ? fill.side : null,
        proposed_qty:
          typeof fill.quantity === 'number' && Number.isInteger(fill.quantity) ? fill.quantity : null,
        proposed_price:
          typeof fill.fill_price === 'number' && Number.isFinite(fill.fill_price)
            ? fill.fill_price
            : null,
        metric_value: safeMetric,
        threshold_value: safeThresh,
        action_taken: actionTaken,
        details,
        created_at: new Date().toISOString(),
      });
    };

    // -1. Fail-closed numeric and domain input validation before any comparisons/math
    const inputErrors: string[] = [];
    if (typeof fill.symbol !== 'string' || fill.symbol.trim().length === 0) {
      inputErrors.push('symbol');
    }
    if (fill.side !== 'BUY' && fill.side !== 'SELL') {
      inputErrors.push('side');
    }
    if (typeof fill.fill_price !== 'number' || !Number.isFinite(fill.fill_price) || fill.fill_price <= 0) {
      inputErrors.push('fill_price');
    }
    if (
      typeof fill.mid_price_at_fill !== 'number' ||
      !Number.isFinite(fill.mid_price_at_fill) ||
      fill.mid_price_at_fill <= 0
    ) {
      inputErrors.push('mid_price_at_fill');
    }
    if (
      fill.fair_value_at_fill !== undefined &&
      (typeof fill.fair_value_at_fill !== 'number' ||
        !Number.isFinite(fill.fair_value_at_fill) ||
        fill.fair_value_at_fill <= 0)
    ) {
      inputErrors.push('fair_value_at_fill');
    }
    if (
      typeof fill.quantity !== 'number' ||
      !Number.isInteger(fill.quantity) ||
      fill.quantity <= 0 ||
      !Number.isSafeInteger(fill.quantity)
    ) {
      inputErrors.push('quantity');
    }
    if (
      typeof fill.quote_age_ms !== 'number' ||
      !Number.isFinite(fill.quote_age_ms) ||
      fill.quote_age_ms < 0
    ) {
      inputErrors.push('quote_age_ms');
    }
    if (typeof fill.ts_ms !== 'number' || !Number.isFinite(fill.ts_ms) || fill.ts_ms <= 0) {
      inputErrors.push('ts_ms');
    }
    if (typeof fill.seq !== 'number' || !Number.isInteger(fill.seq) || fill.seq < 0) {
      inputErrors.push('seq');
    }
    if (
      fill.snipe_score !== undefined &&
      (typeof fill.snipe_score !== 'number' || !Number.isFinite(fill.snipe_score))
    ) {
      inputErrors.push('snipe_score');
    }
    if (
      fill.quote_issued_ts_ms !== undefined &&
      (typeof fill.quote_issued_ts_ms !== 'number' ||
        !Number.isFinite(fill.quote_issued_ts_ms) ||
        fill.quote_issued_ts_ms <= 0)
    ) {
      inputErrors.push('quote_issued_ts_ms');
    }
    if (!Number.isFinite(ctx.totalEquityPnl) || !Number.isFinite(ctx.peakEquityPnl)) {
      inputErrors.push('equity_context');
    }

    if (inputErrors.length > 0) {
      record('INVALID_INPUT', 'BREACH', inputErrors.length, 0, 'REJECT_TRADE', {
        invalid_fields: inputErrors.join(','),
      });
      return {
        allowed: false,
        triggerKillSwitch: false,
        adaptiveSpreadMult: 1.0,
        violations,
      };
    }

    const existingPos = ctx.positions[fill.symbol] ?? {
      symbol: fill.symbol,
      inventory: 0,
      avgCost: fill.mid_price_at_fill,
      realizedPnl: 0,
      mtmPnl: 0,
      lastMid: fill.mid_price_at_fill,
    };

    // 0. UNKNOWN_INSTRUMENT: Reject any symbol missing from shared instrument registry
    const registry = ctx.instrumentRegistry ?? DEFAULT_INSTRUMENT_REGISTRY;
    const instrument = registry[fill.symbol];
    if (!instrument) {
      allowed = false;
      record('UNKNOWN_INSTRUMENT', 'BREACH', 0, 1, 'REJECT_TRADE', {
        symbol: fill.symbol,
        reason: `Instrument "${fill.symbol}" is not registered in shared instruments.json`,
      });
    }

    const deltaQty = fill.side === 'BUY' ? fill.quantity : -fill.quantity;
    const projectedInv = existingPos.inventory + deltaQty;
    const isRiskReducing = Math.abs(projectedInv) < Math.abs(existingPos.inventory);

    // 1. KILL_SWITCH_ACTIVE
    if (ctx.halted) {
      allowed = false;
      record('KILL_SWITCH_ACTIVE', 'CRITICAL', 1, 0, 'REJECT_TRADE', {
        reason: 'Global kill switch active; all trades locked.',
      });
    }

    // 1b. CLOCK_SKEW_EXCEEDED (measured strictly at ingress before internal DB lock queue waiting)
    let authoritativeQuoteAgeMs = fill.quote_age_ms;
    const ingressNowMs = ctx.ingressNowMs ?? ctx.gatewayNowMs ?? Date.now();
    const evalNowMs = ctx.gatewayNowMs ?? ingressNowMs;
    const internalQueueDelayMs = Number(Math.max(0, evalNowMs - ingressNowMs).toFixed(3));
    if (fill.quote_issued_ts_ms !== undefined) {
      if (!Number.isFinite(fill.quote_issued_ts_ms) || fill.quote_issued_ts_ms <= 0) {
        allowed = false;
        record('CLOCK_SKEW_EXCEEDED', 'BREACH', 0, this.config.maxClockSkewMs, 'REJECT_TRADE', {
          reason: 'Invalid or non-positive quote_issued_ts_ms',
          quote_issued_ts_ms: fill.quote_issued_ts_ms,
        });
      } else {
        const observedSkewMs = ingressNowMs - (fill.quote_issued_ts_ms + fill.quote_age_ms);
        const absSkewMs = Math.abs(observedSkewMs);
        if (absSkewMs > this.config.maxClockSkewMs) {
          allowed = false;
          record('CLOCK_SKEW_EXCEEDED', 'BREACH', absSkewMs, this.config.maxClockSkewMs, 'REJECT_TRADE', {
            observed_skew_ms: Number(observedSkewMs.toFixed(3)),
            ingress_now_ms: ingressNowMs,
            gateway_now_ms: evalNowMs,
            internal_queue_delay_ms: internalQueueDelayMs,
            quote_issued_ts_ms: fill.quote_issued_ts_ms,
            reported_quote_age_ms: fill.quote_age_ms,
          });
        }
        authoritativeQuoteAgeMs = Math.max(fill.quote_age_ms, ingressNowMs - fill.quote_issued_ts_ms);
      }
    }

    // 2. STALE_QUOTE_TTL
    if (authoritativeQuoteAgeMs > this.config.maxQuoteAgeMs) {
      allowed = false;
      record('STALE_QUOTE_TTL', 'BREACH', authoritativeQuoteAgeMs, this.config.maxQuoteAgeMs, 'REJECT_TRADE', {
        counterparty: fill.counterparty_type ?? 'UNSPECIFIED',
        snipe_score: fill.snipe_score,
        reported_quote_age_ms: fill.quote_age_ms,
        internal_queue_delay_ms: internalQueueDelayMs,
      });
    }

    // 3. MAX_INVENTORY_PER_ASSET
    const maxInv = this.config.maxInventoryBySymbol[fill.symbol] ?? this.config.defaultMaxInventory;
    if (Math.abs(projectedInv) > maxInv && !isRiskReducing) {
      allowed = false;
      record('MAX_INVENTORY_PER_ASSET', 'BREACH', Math.abs(projectedInv), maxInv, 'REJECT_TRADE', {
        current_inventory: existingPos.inventory,
        projected_inventory: projectedInv,
      });
    }

    // 4. MAX_NOTIONAL_EXPOSURE
    let projectedGrossNotional = ctx.externalGrossNotional ?? 0;
    for (const [sym, pos] of Object.entries(ctx.positions)) {
      const inv = sym === fill.symbol ? projectedInv : pos.inventory;
      const px = sym === fill.symbol ? fill.fill_price : pos.lastMid || fill.mid_price_at_fill;
      projectedGrossNotional += Math.abs(inv * px);
    }
    if (!ctx.positions[fill.symbol]) {
      projectedGrossNotional += Math.abs(projectedInv * fill.fill_price);
    }
    if (projectedGrossNotional > this.config.maxNotionalExposure && !isRiskReducing) {
      allowed = false;
      record(
        'MAX_NOTIONAL_EXPOSURE',
        'BREACH',
        projectedGrossNotional,
        this.config.maxNotionalExposure,
        'REJECT_TRADE',
        { projected_gross_notional: Number(projectedGrossNotional.toFixed(2)) },
      );
    }

    // 5. MAX_DRAWDOWN_KILL_SWITCH
    const peakCapital = Math.max(this.config.initialCapital, this.config.initialCapital + ctx.peakEquityPnl);
    const currentCapital = this.config.initialCapital + ctx.totalEquityPnl;
    const drawdownPct = Math.max(0, (peakCapital - currentCapital) / peakCapital);
    if (drawdownPct > this.config.maxDrawdownPct) {
      allowed = false;
      triggerKillSwitch = true;
      record(
        'MAX_DRAWDOWN_KILL_SWITCH',
        'CRITICAL',
        drawdownPct * 100,
        this.config.maxDrawdownPct * 100,
        'KILL_SWITCH',
        {
          peak_capital: Number(peakCapital.toFixed(2)),
          current_capital: Number(currentCapital.toFixed(2)),
          drawdown_pct: Number((drawdownPct * 100).toFixed(2)),
        },
      );
    }

    // 6. FAT_FINGER_PRICE_BAND: Gateway computes authoritative yields from price + instrument registry terms
    if (this.config.fatFingerMode === 'yield_bps') {
      const overrideTerms = ctx.bondTermsBySymbol?.[fill.symbol];
      const terms: BondTerms | undefined = overrideTerms ?? (instrument
        ? {
            couponBps: instrument.couponBps,
            maturityYears: instrument.maturityYears,
            frequency: instrument.frequency,
            dayCount: instrument.dayCount,
            faceValue: instrument.faceValue,
          }
        : undefined);
      if (!terms) {
        allowed = false;
        record('FAT_FINGER_PRICE_BAND', 'BREACH', 9999, this.config.maxYieldBandBps, 'REJECT_TRADE', {
          mode: 'yield_bps',
          reason: `No authoritative bond terms configured for symbol ${fill.symbol}`,
        });
      } else {
        const computedFillYtmPct = solveYtmPctFromPrice(fill.fill_price, terms);
        const computedMidYtmPct = solveYtmPctFromPrice(fill.mid_price_at_fill, terms);
        const yieldDevBps = Math.abs(computedFillYtmPct - computedMidYtmPct) * 100;
        if (yieldDevBps > this.config.maxYieldBandBps) {
          allowed = false;
          record(
            'FAT_FINGER_PRICE_BAND',
            'BREACH',
            yieldDevBps,
            this.config.maxYieldBandBps,
            'REJECT_TRADE',
            {
              mode: 'yield_bps',
              computed_fill_ytm_pct: computedFillYtmPct,
              computed_mid_ytm_pct: computedMidYtmPct,
              ignored_producer_fill_ytm_pct: fill.fill_ytm_pct ?? null,
            },
          );
        }
      }
    } else {
      const deviationPct =
        Math.abs(fill.fill_price - fill.mid_price_at_fill) / Math.max(1e-6, fill.mid_price_at_fill);
      if (deviationPct > this.config.maxPriceBandPct) {
        allowed = false;
        record(
          'FAT_FINGER_PRICE_BAND',
          'BREACH',
          deviationPct * 100,
          this.config.maxPriceBandPct * 100,
          'REJECT_TRADE',
          { mode: 'price_pct', mid_price: fill.mid_price_at_fill },
        );
      }
    }

    // 7. MARKET_BLACKOUT_WINDOW
    const nowUtc = ctx.nowUtc ?? new Date(fill.ts_ms);
    if (ctx.chaos.blackout_active || isWithinUtcBlackout(nowUtc, this.config.blackoutUtcWindows)) {
      allowed = false;
      record('MARKET_BLACKOUT_WINDOW', 'BREACH', 1, 0, 'REJECT_TRADE', {
        reason: 'Trading prohibited during market blackout/close window.',
      });
    }

    // 8. MAX_TOXIC_FILL_RATE (label-free, observable telemetry & fail-closed stale guard)
    const telemetryInvalid =
      !Number.isFinite(ctx.rollingToxicFillRate) ||
      ctx.rollingToxicFillRate < 0 ||
      ctx.rollingToxicFillRate > 1 ||
      !Number.isFinite(ctx.settledSampleCount) ||
      ctx.settledSampleCount < 0;
    const telemetryUnavailable =
      telemetryInvalid || Boolean(ctx.telemetryStale) || Boolean(ctx.symbolTelemetryStale);

    if (telemetryUnavailable) {
      adaptiveSpreadMult = Math.max(adaptiveSpreadMult, this.config.critSpreadMult);
      if (!isRiskReducing) {
        allowed = false;
        record(
          'MAX_TOXIC_FILL_RATE',
          'CRITICAL',
          100,
          this.config.maxToxicFillRate * 100,
          'THROTTLE',
          {
            adaptive_spread_mult: adaptiveSpreadMult,
            reason: 'TOXIC_TELEMETRY_UNAVAILABLE_OR_STALE',
          },
        );
      }
    } else if (ctx.settledSampleCount >= this.config.toxicMinSamples) {
      if (ctx.rollingToxicFillRate >= this.config.maxToxicFillRate) {
        adaptiveSpreadMult = this.config.critSpreadMult;
        if (!isRiskReducing) {
          allowed = false;
          record(
            'MAX_TOXIC_FILL_RATE',
            'CRITICAL',
            ctx.rollingToxicFillRate * 100,
            this.config.maxToxicFillRate * 100,
            'THROTTLE',
            {
              adaptive_spread_mult: adaptiveSpreadMult,
              counterparty_type: fill.counterparty_type ?? 'UNSPECIFIED',
            },
          );
        }
      } else if (ctx.rollingToxicFillRate >= this.config.warnToxicFillRate) {
        adaptiveSpreadMult = this.config.warnSpreadMult;
      }
    }

    return {
      allowed,
      triggerKillSwitch,
      adaptiveSpreadMult,
      violations,
    };
  }
}
