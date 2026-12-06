from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import time
from typing import Any, Callable, Dict, List, Literal, Optional
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, Field, model_validator


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class CounterpartyType(str, Enum):
    PREDATOR = "PREDATOR"
    NOISE_FLOW = "NOISE_FLOW"


class InstrumentSpec(BaseModel):
    symbol: str
    name: str
    sector: str
    coupon_bps: int
    maturity_years: float
    tick_size: float
    lot_size: int
    max_inventory: int
    ref_price: float
    base_vol_annual: float = 0.045
    par_value: float = 100.0
    frequency: int = 2
    day_count: str = "ACT/ACT"


class BondRiskMetrics(BaseModel):
    symbol: str
    clean_price: float
    ytm_pct: float
    macaulay_duration: float
    modified_duration: float
    unit_dv01: float
    inventory: int
    position_dv01: float
    abs_dv01: float


class PortfolioDv01Summary(BaseModel):
    net_dv01: float
    gross_dv01: float
    by_symbol: Dict[str, BondRiskMetrics]


class OrderBookLevel(BaseModel):
    price: float
    size: int
    is_mm_quote: bool = False


class OrderBookSnapshot(BaseModel):
    symbol: str
    fair_value: float
    mid_price: float
    bids: List[OrderBookLevel]
    asks: List[OrderBookLevel]
    imbalance: float
    timestamp_ms: int


class QuoteEvent(BaseModel):
    quote_id: str = Field(default_factory=lambda: str(uuid4()))
    seq: int
    symbol: str
    bid_price: float
    ask_price: float
    bid_size: int
    ask_size: int
    bid_ytm_pct: float
    ask_ytm_pct: float
    fair_ytm_pct: float
    unit_dv01: float
    position_dv01: float
    reservation_price: float
    fair_value: float
    perceived_fair_value: float
    spread_bps: float
    inventory: int
    volatility_annual: float
    quote_age_ms: float
    quote_issued_ts_ms: int = 0
    status: Literal["ACTIVE", "THROTTLED", "HALTED", "FROZEN"] = "ACTIVE"
    ts_ms: int


def deterministic_order_id(
    seq: int,
    symbol: str,
    side: str,
    fill_price: float,
    quantity: int,
    counterparty_type: str,
    ts_ms: int,
) -> str:
    key = f"aegismm:{seq}:{symbol}:{side}:{fill_price:.6f}:{quantity}:{counterparty_type}:{ts_ms}"
    return str(uuid5(NAMESPACE_URL, key))


class FillProposal(BaseModel):
    order_id: str = ""
    trade_id: str = ""
    quote_id: Optional[str] = None
    seq: int
    symbol: str
    side: Side
    fill_price: float
    quantity: int
    mid_price_at_fill: float
    fair_value_at_fill: float
    fill_ytm_pct: Optional[float] = None
    mid_ytm_pct: Optional[float] = None
    counterparty_type: CounterpartyType
    quote_age_ms: float
    quote_issued_ts_ms: int = 0
    snipe_score: float = 0.0
    ts_ms: int

    @model_validator(mode="after")
    def _ensure_deterministic_ids(self) -> "FillProposal":
        if not self.order_id:
            self.order_id = deterministic_order_id(
                seq=self.seq,
                symbol=self.symbol,
                side=self.side.value,
                fill_price=self.fill_price,
                quantity=self.quantity,
                counterparty_type=self.counterparty_type.value,
                ts_ms=self.ts_ms,
            )
        if not self.trade_id:
            self.trade_id = self.order_id
        return self


class ChaosConfig(BaseModel):
    latency_ms: int = Field(default=0, ge=0, le=3000)
    packet_loss_pct: float = Field(default=0.0, ge=0.0, le=80.0)
    stale_quote_freeze: bool = False
    vol_multiplier: float = Field(default=1.0, ge=0.5, le=10.0)
    predator_aggression: float = Field(default=1.0, ge=0.0, le=5.0)
    blackout_active: bool = False


class PolicyFeedback(BaseModel):
    event_id: Optional[str] = None
    run_id: Optional[str] = None
    reset_authorized: bool = False
    halted: bool = False
    halt_reason: Optional[str] = None
    toxic_fill_rate: float = 0.0
    adaptive_spread_mult: float = 1.0
    rejected_trade_ids: List[str] = Field(default_factory=list)
    synced_inventories: Optional[Dict[str, int]] = None


class MarketShockRequest(BaseModel):
    symbol: str
    bps_jump: float = Field(ge=-2500.0, le=2500.0)


class TickEnvelope(BaseModel):
    type: Literal["TICK_BUNDLE"] = "TICK_BUNDLE"
    config_hash: str = ""
    seq: int
    ts_ms: int
    queue_lag_ms: float
    dropped_ticks_delta: int
    stream_backlog: int = 0
    strategy_profile: str = "phase2_baseline"
    chaos: ChaosConfig
    books: List[OrderBookSnapshot]
    quotes: List[QuoteEvent]
    fill_proposals: List[FillProposal]
    mid_prices: Dict[str, float]
    portfolio_dv01: PortfolioDv01Summary
    phase3_state: Optional[Dict[str, Any]] = None


class MonotonicWallClock:
    """Monotonic-anchored wall clock that cannot jump backwards across NTP steps."""

    def __init__(
        self,
        wall_ms_fn: Optional[Callable[[], int]] = None,
        mono_ns_fn: Optional[Callable[[], int]] = None,
    ) -> None:
        self._mono_ns_fn: Callable[[], int] = mono_ns_fn or time.monotonic_ns
        initial_wall_ms = (
            wall_ms_fn()
            if wall_ms_fn is not None
            else int(datetime.now(timezone.utc).timestamp() * 1000)
        )
        self._wall_base_ms: int = initial_wall_ms
        self._mono_base_ns: int = self._mono_ns_fn()
        self._last_ms: int = initial_wall_ms

    def now_ms(self) -> int:
        elapsed_ms = max(0, (self._mono_ns_fn() - self._mono_base_ns) // 1_000_000)
        candidate = self._wall_base_ms + elapsed_ms
        if candidate < self._last_ms:
            return self._last_ms
        self._last_ms = candidate
        return candidate


_DEFAULT_CLOCK = MonotonicWallClock()


def utc_now_ms() -> int:
    return _DEFAULT_CLOCK.now_ms()
