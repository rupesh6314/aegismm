export type Side = 'BUY' | 'SELL';
export type CounterpartyType = 'PREDATOR' | 'NOISE_FLOW';
export type Severity = 'WARN' | 'BREACH' | 'CRITICAL';
export type ActionTaken = 'REJECT_TRADE' | 'REJECT_QUOTE' | 'THROTTLE' | 'KILL_SWITCH';

export type InvariantRuleCode =
  | 'KILL_SWITCH_ACTIVE'
  | 'STALE_QUOTE_TTL'
  | 'MAX_INVENTORY_PER_ASSET'
  | 'MAX_NOTIONAL_EXPOSURE'
  | 'MAX_DRAWDOWN_KILL_SWITCH'
  | 'FAT_FINGER_PRICE_BAND'
  | 'MARKET_BLACKOUT_WINDOW'
  | 'MAX_TOXIC_FILL_RATE'
  | 'CONFIG_HASH_MISMATCH'
  | 'UNKNOWN_INSTRUMENT'
  | 'CLOCK_SKEW_EXCEEDED'
  | 'INVALID_INPUT';

export interface InstrumentRegistryEntry {
  symbol: string;
  name: string;
  sector: string;
  couponBps: number;
  maturityYears: number;
  frequency: number;
  dayCount: string;
  faceValue: number;
  tickSize: number;
  lotSize: number;
  maxInventory: number;
  refPrice: number;
}

export interface OrderBookLevel {
  price: number;
  size: number;
  is_mm_quote: boolean;
}

export interface OrderBookSnapshot {
  symbol: string;
  fair_value: number;
  mid_price: number;
  bids: OrderBookLevel[];
  asks: OrderBookLevel[];
  imbalance: number;
  timestamp_ms: number;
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
  quote_issued_ts_ms?: number;
  status: 'ACTIVE' | 'THROTTLED' | 'HALTED' | 'FROZEN';
  ts_ms: number;
}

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

export type FatFingerMode = 'price_pct' | 'yield_bps';

export interface FillProposal {
  order_id?: string;
  trade_id: string;
  quote_id?: string | null;
  seq: number;
  symbol: string;
  side: Side;
  fill_price: number;
  quantity: number;
  mid_price_at_fill: number;
  fair_value_at_fill: number;
  fill_ytm_pct?: number;
  mid_ytm_pct?: number;
  counterparty_type?: CounterpartyType | string;
  quote_age_ms: number;
  quote_issued_ts_ms?: number;
  snipe_score: number;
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

export interface TickEnvelope {
  type: 'TICK_BUNDLE';
  config_hash?: string;
  seq: number;
  ts_ms: number;
  queue_lag_ms: number;
  dropped_ticks_delta: number;
  stream_backlog?: number;
  strategy_profile?: StrategyProfile;
  chaos: ChaosConfig;
  books: OrderBookSnapshot[];
  quotes: QuoteEvent[];
  fill_proposals: FillProposal[];
  mid_prices: Record<string, number>;
  portfolio_dv01?: PortfolioDv01Summary;
  phase3_state?: Phase3TelemetrySnapshot | null;
}

export interface InvariantPolicyConfig {
  initialCapital: number;
  defaultMaxInventory: number;
  maxInventoryBySymbol: Record<string, number>;
  maxNotionalExposure: number;
  maxDrawdownPct: number;
  maxToxicFillRate: number;
  warnToxicFillRate: number;
  toxicMinSamples: number;
  warnSpreadMult: number;
  critSpreadMult: number;
  maxQuoteAgeMs: number;
  maxClockSkewMs: number;
  fatFingerMode: FatFingerMode;
  maxPriceBandPct: number;
  maxYieldBandBps: number;
  toxicMarkoutThresholdBps: number;
  blackoutUtcWindows: Array<{ startUtcHHMM: string; endUtcHHMM: string }>;
}

export interface ViolationRecord {
  violation_id: string;
  run_id: string;
  rule_code: InvariantRuleCode;
  severity: Severity;
  symbol: string;
  proposed_side: Side | null;
  proposed_qty: number | null;
  proposed_price: number | null;
  metric_value: number;
  threshold_value: number;
  action_taken: ActionTaken;
  details: Record<string, string | number | boolean | null>;
  created_at: string;
}

export interface RegretObservation {
  trade_id: string;
  symbol: string;
  side: Side;
  fill_price: number;
  quantity: number;
  counterparty_type: CounterpartyType;
  mid_100ms: number | null;
  mid_500ms: number | null;
  mid_1000ms: number | null;
  markout_100ms_bps: number | null;
  markout_500ms_bps: number | null;
  markout_1000ms_bps: number | null;
  regret_pnl_500ms: number | null;
  is_toxic_fill: boolean;
  status: 'PENDING' | 'PARTIAL' | 'SETTLED';
  fill_time: string;
}

export interface PositionState {
  symbol: string;
  inventory: number;
  avgCost: number;
  realizedPnl: number;
  mtmPnl: number;
  lastMid: number;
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

export interface PnlHistoryPoint {
  tsMs: number;
  realizedPnl: number;
  mtmPnl: number;
  totalPnl: number;
  cumulativeRegret: number;
  toxicFillRate: number;
  queueLagMs: number;
}

export interface CommitFillResult {
  accepted: boolean;
  deduplicated?: boolean;
  orderId: string;
  tradeId: string;
  triggerKillSwitch: boolean;
  adaptiveSpreadMult: number;
  violations: ViolationRecord[];
  inventoryAfter: number;
  feedbackDelivered?: boolean;
  internalQueueDelayMs?: number;
}
