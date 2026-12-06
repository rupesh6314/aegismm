import { computeModifiedDurationFromPrice } from './bond_math.js';
import type { DbClient } from './db/client.js';
import type {
  CounterpartyType,
  FillProposal,
  InstrumentRegistryEntry,
  RegretObservation,
  Side,
} from './types.js';

interface PendingProbe {
  tradeId: string;
  seq: number;
  symbol: string;
  side: Side;
  fillPrice: number;
  quantity: number;
  counterpartyType: CounterpartyType;
  fillTsMs: number;
  fillTimeIso: string;
  baselinePeerMids: Record<string, number>;
  mid100: number | null;
  mid500: number | null;
  mid1000: number | null;
  markout100Bps: number | null;
  markout500Bps: number | null;
  markout1000Bps: number | null;
  idiosyncratic500Bps: number | null;
  regretPnl500: number | null;
  isToxic: boolean;
  status: 'PENDING' | 'PARTIAL' | 'SETTLED';
}

export function computeMarkoutBps(side: Side, fillPrice: number, futureMid: number): number {
  if (!Number.isFinite(fillPrice) || !Number.isFinite(futureMid) || fillPrice <= 0 || futureMid <= 0) {
    return 0;
  }
  const raw =
    side === 'BUY'
      ? ((futureMid - fillPrice) / fillPrice) * 10000
      : ((fillPrice - futureMid) / fillPrice) * 10000;
  return Number(raw.toFixed(4));
}

/**
 * Computes DV01-/Modified-Duration-aware expected market price return (in price-return bps)
 * for target `symbol` from peer instruments under a parallel yield shift model:
 *   impliedYieldShiftBps = sum_{j != i}(D_j * (-r_j)) / sum_{j != i}(D_j^2)
 *   expectedPriceRetBps_i = -D_i * impliedYieldShiftBps
 * Returns null if zero valid peer instruments exist (caller falls back to raw markout).
 */
export function computeDv01NormalizedExpectedMoveBps(
  symbol: string,
  baselineMids: Record<string, number>,
  currentMids: Record<string, number>,
  durationsBySymbol: Record<string, number>,
): number | null {
  const targetDur = Math.max(0.25, durationsBySymbol[symbol] ?? 1.0);
  let weightedYieldNum = 0;
  let weightedYieldDen = 0;
  let count = 0;

  for (const [peerSym, basePx] of Object.entries(baselineMids)) {
    if (peerSym === symbol || !Number.isFinite(basePx) || basePx <= 0) continue;
    const currPx = currentMids[peerSym];
    if (currPx === undefined || !Number.isFinite(currPx) || currPx <= 0) continue;
    const retBps = ((currPx - basePx) / basePx) * 10000;
    const peerDur = Math.max(0.25, durationsBySymbol[peerSym] ?? 1.0);
    weightedYieldNum += peerDur * -retBps;
    weightedYieldDen += peerDur * peerDur;
    count += 1;
  }

  if (count === 0 || weightedYieldDen <= 1e-12) {
    return null;
  }
  const impliedYieldShiftBps = weightedYieldNum / weightedYieldDen;
  return -targetDur * impliedYieldShiftBps;
}

export class RegretTracker {
  private pending = new Map<string, PendingProbe>();
  private recentSettled: Array<RegretObservation & { _fillTsMs: number; _seq: number }> = [];
  private seenTradeIds = new Set<string>();
  private seenTradeOrder: string[] = [];
  private readonly maxDedupIds = 2000;
  private duplicateFillCount = 0;
  private toxicThresholdBps: number;
  private overdueThresholdMs: number;
  private expiryThresholdMs: number;
  private durationsBySymbol: Record<string, number> = {};
  private invalidTelemetrySymbols = new Set<string>();
  private cumulativeRegretDollars = 0;
  private expiredOrphanCount = 0;

  constructor(
    toxicThresholdBps = 1.5,
    options?: {
      instruments?: Record<string, InstrumentRegistryEntry>;
      overdueThresholdMs?: number;
      expiryThresholdMs?: number;
    },
  ) {
    this.toxicThresholdBps = toxicThresholdBps;
    this.overdueThresholdMs = options?.overdueThresholdMs ?? 1500;
    this.expiryThresholdMs = options?.expiryThresholdMs ?? 5000;
    if (options?.instruments) {
      this.setInstruments(options.instruments);
    }
  }

  public getDuplicateFillCount(): number {
    return this.duplicateFillCount;
  }

  public setInstruments(instruments: Record<string, InstrumentRegistryEntry>): void {
    const out: Record<string, number> = {};
    for (const [sym, inst] of Object.entries(instruments)) {
      out[sym] = computeModifiedDurationFromPrice(inst.refPrice, {
        couponBps: inst.couponBps,
        maturityYears: inst.maturityYears,
        frequency: inst.frequency,
        dayCount: inst.dayCount,
        faceValue: inst.faceValue,
      });
    }
    this.durationsBySymbol = out;
  }

  public setToxicThresholdBps(bps: number): void {
    this.toxicThresholdBps = bps;
  }

  public reset(): void {
    this.pending.clear();
    this.recentSettled = [];
    this.seenTradeIds.clear();
    this.seenTradeOrder = [];
    this.duplicateFillCount = 0;
    this.invalidTelemetrySymbols.clear();
    this.cumulativeRegretDollars = 0;
    this.expiredOrphanCount = 0;
  }

  public registerFill(
    fill: FillProposal,
    baselineMids: Record<string, number> = {},
  ): RegretObservation {
    const normalizedCp: CounterpartyType =
      fill.counterparty_type === 'PREDATOR' ? 'PREDATOR' : 'NOISE_FLOW';
    if (this.seenTradeIds.has(fill.trade_id)) {
      this.duplicateFillCount += 1;
      const existingPending = this.pending.get(fill.trade_id);
      if (existingPending) {
        return this.toObservation(existingPending);
      }
      const existingSettled = this.recentSettled.find((o) => o.trade_id === fill.trade_id);
      if (existingSettled) {
        return existingSettled;
      }
      return {
        trade_id: fill.trade_id,
        symbol: fill.symbol,
        side: fill.side,
        fill_price: fill.fill_price,
        quantity: fill.quantity,
        counterparty_type: normalizedCp,
        mid_100ms: null,
        mid_500ms: null,
        mid_1000ms: null,
        markout_100ms_bps: null,
        markout_500ms_bps: null,
        markout_1000ms_bps: null,
        regret_pnl_500ms: null,
        is_toxic_fill: false,
        status: 'SETTLED',
        fill_time: new Date(fill.ts_ms).toISOString(),
      };
    }
    this.seenTradeIds.add(fill.trade_id);
    this.seenTradeOrder.push(fill.trade_id);
    if (this.seenTradeOrder.length > this.maxDedupIds) {
      const oldest = this.seenTradeOrder.shift();
      if (oldest !== undefined) {
        this.seenTradeIds.delete(oldest);
      }
    }
    const cleanBaseline: Record<string, number> = {};
    for (const [sym, px] of Object.entries(baselineMids)) {
      if (typeof px === 'number' && Number.isFinite(px) && px > 0) {
        cleanBaseline[sym] = px;
      }
    }
    const probe: PendingProbe = {
      tradeId: fill.trade_id,
      seq: fill.seq,
      symbol: fill.symbol,
      side: fill.side,
      fillPrice: fill.fill_price,
      quantity: fill.quantity,
      counterpartyType: normalizedCp,
      fillTsMs: fill.ts_ms,
      fillTimeIso: new Date(fill.ts_ms).toISOString(),
      baselinePeerMids: cleanBaseline,
      mid100: null,
      mid500: null,
      mid1000: null,
      markout100Bps: null,
      markout500Bps: null,
      markout1000Bps: null,
      idiosyncratic500Bps: null,
      regretPnl500: null,
      isToxic: false,
      status: 'PENDING',
    };
    this.pending.set(fill.trade_id, probe);
    return this.toObservation(probe);
  }

  public async advanceWithTick(
    nowMs: number,
    midPrices: Record<string, number>,
    db?: DbClient,
  ): Promise<RegretObservation[]> {
    const updated: RegretObservation[] = [];

    // Track invalid vs valid symbol prices explicitly
    for (const [sym, px] of Object.entries(midPrices)) {
      if (typeof px !== 'number' || !Number.isFinite(px) || px <= 0) {
        this.invalidTelemetrySymbols.add(sym);
      } else {
        this.invalidTelemetrySymbols.delete(sym);
      }
    }

    for (const [tradeId, probe] of Array.from(this.pending.entries())) {
      const elapsed = nowMs - probe.fillTsMs;
      const currentMid = midPrices[probe.symbol];

      if (currentMid !== undefined && (typeof currentMid !== 'number' || !Number.isFinite(currentMid) || currentMid <= 0)) {
        // Keep probe untouched when symbol mid is corrupt/invalid; invalidTelemetrySymbols marks fail-closed
        if (elapsed >= this.expiryThresholdMs) {
          this.pending.delete(tradeId);
          this.expiredOrphanCount += 1;
        }
        continue;
      }

      if (currentMid === undefined) {
        if (elapsed >= this.expiryThresholdMs) {
          this.pending.delete(tradeId);
          this.expiredOrphanCount += 1;
        }
        continue;
      }

      let changed = false;

      if (probe.mid100 === null && elapsed >= 100) {
        probe.mid100 = currentMid;
        probe.markout100Bps = computeMarkoutBps(probe.side, probe.fillPrice, currentMid);
        probe.status = 'PARTIAL';
        changed = true;
      }

      if (probe.mid500 === null && elapsed >= 500) {
        probe.mid500 = currentMid;
        probe.markout500Bps = computeMarkoutBps(probe.side, probe.fillPrice, currentMid);
        const expectedPeerMove = computeDv01NormalizedExpectedMoveBps(
          probe.symbol,
          probe.baselinePeerMids,
          midPrices,
          this.durationsBySymbol,
        );
        const signedExpected =
          expectedPeerMove === null
            ? 0
            : probe.side === 'BUY'
              ? expectedPeerMove
              : -expectedPeerMove;
        const excess500Bps = probe.markout500Bps - signedExpected;
        probe.idiosyncratic500Bps = Number(excess500Bps.toFixed(4));
        probe.isToxic = excess500Bps < -this.toxicThresholdBps;

        const adverseDollars = Math.max(
          0,
          (-excess500Bps / 10000) * probe.fillPrice * probe.quantity,
        );
        probe.regretPnl500 = Number(adverseDollars.toFixed(6));
        this.cumulativeRegretDollars += probe.regretPnl500;
        probe.status = 'PARTIAL';
        changed = true;
      }

      if (probe.mid1000 === null && elapsed >= 1000) {
        probe.mid1000 = currentMid;
        probe.markout1000Bps = computeMarkoutBps(probe.side, probe.fillPrice, currentMid);
        const expectedPeer1000 = computeDv01NormalizedExpectedMoveBps(
          probe.symbol,
          probe.baselinePeerMids,
          midPrices,
          this.durationsBySymbol,
        );
        const signedExpected1000 =
          expectedPeer1000 === null
            ? 0
            : probe.side === 'BUY'
              ? expectedPeer1000
              : -expectedPeer1000;
        const excess1000Bps = probe.markout1000Bps - signedExpected1000;

        if (
          probe.isToxic &&
          probe.idiosyncratic500Bps !== null &&
          probe.idiosyncratic500Bps > -this.toxicThresholdBps * 2 &&
          excess1000Bps >= 0
        ) {
          probe.isToxic = false;
        } else if (!probe.isToxic && excess1000Bps < -this.toxicThresholdBps) {
          probe.isToxic = true;
        }
        probe.status = 'SETTLED';
        changed = true;
      }

      if (changed) {
        if (db) {
          await db.query(
            `UPDATE regret_observations
             SET mid_100ms = $2,
                 mid_500ms = $3,
                 mid_1000ms = $4,
                 markout_100ms_bps = $5,
                 markout_500ms_bps = $6,
                 markout_1000ms_bps = $7,
                 regret_pnl_500ms = $8,
                 is_toxic_fill = $9,
                 status = $10,
                 updated_at = NOW()
             WHERE trade_id = $1`,
            [
              tradeId,
              probe.mid100,
              probe.mid500,
              probe.mid1000,
              probe.markout100Bps,
              probe.markout500Bps,
              probe.markout1000Bps,
              probe.regretPnl500,
              probe.isToxic,
              probe.status,
            ],
          );
        }

        const obs = this.toObservation(probe);
        updated.push(obs);

        if (probe.status === 'SETTLED') {
          this.pending.delete(tradeId);
          this.recentSettled.push({ ...obs, _fillTsMs: probe.fillTsMs, _seq: probe.seq });
          this.recentSettled.sort(
            (a, b) => b._fillTsMs - a._fillTsMs || b._seq - a._seq || (a.trade_id < b.trade_id ? 1 : -1),
          );
          if (this.recentSettled.length > 250) {
            this.recentSettled.length = 250;
          }
        }
      }
    }

    return updated;
  }

  public getRollingMetrics(
    windowSize = 30,
    nowMs?: number,
    minSamples = 8,
  ): {
    toxicFillRate: number;
    settledCount: number;
    avgMarkout500Bps: number;
    cumulativeRegret: number;
    overdueUnsettledCount: number;
    expiredOrphanCount: number;
    telemetryStale: boolean;
    staleSymbols: string[];
  } {
    let overdueUnsettledCount = 0;
    const staleSet = new Set<string>(this.invalidTelemetrySymbols);

    if (nowMs !== undefined) {
      for (const [tradeId, p] of Array.from(this.pending.entries())) {
        const elapsed = nowMs - p.fillTsMs;
        if (p.mid500 === null) {
          if (elapsed >= this.expiryThresholdMs) {
            // Expire orphaned pending probes cleanly so they cannot freeze trading indefinitely
            this.pending.delete(tradeId);
            this.expiredOrphanCount += 1;
          } else if (elapsed >= this.overdueThresholdMs) {
            overdueUnsettledCount += 1;
            staleSet.add(p.symbol);
          }
        }
      }
    }

    const pendingEvaluated = Array.from(this.pending.values())
      .filter((p) => p.markout500Bps !== null)
      .map((p) => ({ ...this.toObservation(p), _fillTsMs: p.fillTsMs, _seq: p.seq }));

    const with500 = [...pendingEvaluated, ...this.recentSettled]
      .sort(
        (a, b) =>
          b._fillTsMs - a._fillTsMs || b._seq - a._seq || (a.trade_id < b.trade_id ? 1 : -1),
      )
      .slice(0, windowSize);

    // Systemic telemetry failure only when overdue/invalid reaches minSamples;
    // single-instrument staleness stays isolated to staleSymbols!
    const telemetryStale =
      overdueUnsettledCount >= minSamples || this.invalidTelemetrySymbols.size >= minSamples;

    if (with500.length === 0) {
      return {
        toxicFillRate: 0,
        settledCount: 0,
        avgMarkout500Bps: 0,
        cumulativeRegret: Number(this.cumulativeRegretDollars.toFixed(4)),
        overdueUnsettledCount,
        expiredOrphanCount: this.expiredOrphanCount,
        telemetryStale,
        staleSymbols: Array.from(staleSet),
      };
    }

    const toxicCount = with500.filter((o) => o.is_toxic_fill).length;
    const sumMarkout = with500.reduce((acc, o) => acc + (o.markout_500ms_bps ?? 0), 0);
    return {
      toxicFillRate: Number((toxicCount / with500.length).toFixed(4)),
      settledCount: with500.length,
      avgMarkout500Bps: Number((sumMarkout / with500.length).toFixed(4)),
      cumulativeRegret: Number(this.cumulativeRegretDollars.toFixed(4)),
      overdueUnsettledCount,
      expiredOrphanCount: this.expiredOrphanCount,
      telemetryStale,
      staleSymbols: Array.from(staleSet),
    };
  }

  public getAllObservations(limit = 60): RegretObservation[] {
    const active = Array.from(this.pending.values()).map((p) => this.toObservation(p));
    return [...active, ...this.recentSettled]
      .sort((a, b) => (a.fill_time < b.fill_time ? 1 : -1))
      .slice(0, limit);
  }

  private toObservation(p: PendingProbe): RegretObservation {
    return {
      trade_id: p.tradeId,
      symbol: p.symbol,
      side: p.side,
      fill_price: p.fillPrice,
      quantity: p.quantity,
      counterparty_type: p.counterpartyType,
      mid_100ms: p.mid100,
      mid_500ms: p.mid500,
      mid_1000ms: p.mid1000,
      markout_100ms_bps: p.markout100Bps,
      markout_500ms_bps: p.markout500Bps,
      markout_1000ms_bps: p.markout1000Bps,
      regret_pnl_500ms: p.regretPnl500,
      is_toxic_fill: p.isToxic,
      status: p.status,
      fill_time: p.fillTimeIso,
    };
  }
}
