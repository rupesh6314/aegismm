export type Side = 'BUY' | 'SELL';

export interface BondRiskMetrics {
  symbol: string;
  clean_price: number;
  ytm_pct: number;
  macaulay_duration: number;
  modified_duration: number;
  unit_dv01: number;
  inventory: number;
  position_dv01: number;
  abs_dv01: number;
}

export interface PortfolioDv01Summary {
  net_dv01: number;
  gross_dv01: number;
  by_symbol: Record<string, BondRiskMetrics>;
}

export interface QuoteEvent {
  quote_id: string;
  seq: number;
  symbol: string;
  bid_price: number;
  ask_price: number;
  bid_size: number;
  ask_size: number;
  bid_ytm_pct?: number;
  ask_ytm_pct?: number;
  fair_ytm_pct?: number;
  unit_dv01?: number;
  position_dv01?: number;
  reservation_price: number;
  fair_value: number;
  perceived_fair_value: number;
  spread_bps: number;
  inventory: number;
  volatility_annual: number;
  quote_age_ms: number;
  status: 'ACTIVE' | 'THROTTLED' | 'HALTED' | 'FROZEN';
  ts_ms: number;
}

export interface ChaosConfig {
  latency_ms: number;
  packet_loss_pct: number;
  stale_quote_freeze: boolean;
  vol_multiplier: number;
  predator_aggression: number;
  blackout_active: boolean;
}

export interface PositionState {
  symbol: string;
  inventory: number;
  avgCost: number;
  realizedPnl: number;
  mtmPnl: number;
  lastMid: number;
}

export interface RegretObservation {
  trade_id: string;
  symbol: string;
  side: Side;
  fill_price: number;
  quantity: number;
  counterparty_type: 'PREDATOR' | 'NOISE_FLOW';
  markout_100ms_bps: number | null;
  markout_500ms_bps: number | null;
  markout_1000ms_bps: number | null;
  regret_pnl_500ms: number | null;
  is_toxic_fill: boolean;
  status: 'PENDING' | 'PARTIAL' | 'SETTLED';
  fill_time: string;
}

export interface ViolationRecord {
  violation_id: string;
  run_id: string;
  rule_code: string;
  severity: 'WARN' | 'BREACH' | 'CRITICAL';
  symbol: string;
  proposed_side: Side | null;
  proposed_qty: number | null;
  proposed_price: number | null;
  metric_value: number;
  threshold_value: number;
  action_taken: string;
  details: Record<string, string | number | boolean | null>;
  created_at: string;
}

export interface HeatmapCell {
  bucketLabel: string;
  bucketTs: number;
  symbol: string;
  totalFills: number;
  toxicFills: number;
  toxicRate: number;
  avgMarkoutBps: number;
}

export interface PnlPoint {
  tsMs: number;
  realizedPnl: number;
  mtmPnl: number;
  totalPnl: number;
  cumulativeRegret: number;
  toxicFillRate: number;
  queueLagMs: number;
}

export type StrategyProfile = 'phase2_baseline' | 'phase3_adaptive';

export interface Phase3SymbolTelemetry {
  symbol: string;
  regime: string;
  regime_confidence: number;
  adaptive_action: string;
  spread_mult: number;
  defensive_action: string;
  latency_state: string;
  toxicity_class: string;
  toxicity_score: number;
  toxic_fill_rate: number;
  risk_reduction_only: boolean;
}

export interface Phase3TelemetrySnapshot {
  strategy_profile: StrategyProfile;
  by_symbol: Record<string, Phase3SymbolTelemetry>;
}

export interface GatewaySnapshot {
  runId: string;
  seq: number;
  dataSourceMode?: 'SIMULATED_QUANT' | 'LIVE_TOURNAMENT';
  strategyProfile?: StrategyProfile;
  strategyRegime?: string;
  phase3State?: Phase3TelemetrySnapshot | null;
  dbBackend: 'postgres' | 'pglite';
  dbLocked: boolean;
  redisStreamActive?: boolean;
  streamBacklog?: number;
  redisPendingCount?: number;
  redisDlqCount?: number;
  quantConnected: boolean;
  halted: boolean;
  haltReason: string | null;
  adaptiveSpreadMult: number;
  staleSymbols?: string[];
  chaos: ChaosConfig;
  portfolioDv01?: PortfolioDv01Summary;
  policyConfig: {
    initialCapital: number;
    maxInventoryBySymbol: Record<string, number>;
    maxNotionalExposure: number;
    maxDrawdownPct: number;
    maxToxicFillRate: number;
    warnToxicFillRate: number;
    maxQuoteAgeMs: number;
    maxPriceBandPct: number;
  };
  telemetry: {
    realizedPnl: number;
    mtmPnl: number;
    totalPnl: number;
    peakEquityPnl: number;
    drawdownDollars: number;
    drawdownPct: number;
    grossNotional: number;
    toxicFillRate: number;
    avgMarkout500Bps: number;
    cumulativeRegret: number;
    settledSamples: number;
    queueLagMs: number;
    droppedTicksTotal: number;
    acceptedTrades: number;
    rejectedTrades: number;
    throughputVerdictsPerSec?: number;
    latencyP50Ms?: number;
    latencyP95Ms?: number;
    latencyP99Ms?: number;
    outboxPending?: number;
    outboxDelivered?: number;
    outboxFailures?: number;
  };
  positions: PositionState[];
  quotes: QuoteEvent[];
  regretLedger: RegretObservation[];
  violations: ViolationRecord[];
  heatmap: HeatmapCell[];
  pnlHistory: PnlPoint[];
}

export interface PostMortemReport {
  mode: string;
  report: string;
  causes?: string[];
  recommendations?: string[];
}
