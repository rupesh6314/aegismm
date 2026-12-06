from __future__ import annotations

from collections import deque
from typing import Deque, Dict, List, Optional, Tuple
import math
import numpy as np

from .models import InstrumentSpec, OrderBookLevel, OrderBookSnapshot, QuoteEvent


DEFAULT_INSTRUMENTS: List[InstrumentSpec] = [
    InstrumentSpec(
        symbol="GOVT-10Y",
        name="10Y Sovereign Benchmark Bond",
        sector="SOVEREIGN",
        coupon_bps=718,
        maturity_years=10.0,
        tick_size=0.005,
        lot_size=10,
        max_inventory=200,
        ref_price=100.00,
        base_vol_annual=0.040,
    ),
    InstrumentSpec(
        symbol="CORP-AAA-5Y",
        name="5Y AAA Corporate Senior Bond",
        sector="CORPORATE_AAA",
        coupon_bps=785,
        maturity_years=5.0,
        tick_size=0.005,
        lot_size=10,
        max_inventory=150,
        ref_price=101.25,
        base_vol_annual=0.048,
    ),
    InstrumentSpec(
        symbol="NBFC-AA-3Y",
        name="3Y AA NBFC Structured NCD",
        sector="NBFC_CREDIT",
        coupon_bps=915,
        maturity_years=3.0,
        tick_size=0.010,
        lot_size=5,
        max_inventory=100,
        ref_price=99.60,
        base_vol_annual=0.065,
    ),
    InstrumentSpec(
        symbol="PSU-AAA-7Y",
        name="7Y PSU Infrastructure Bond",
        sector="PSU_INFRA",
        coupon_bps=760,
        maturity_years=7.0,
        tick_size=0.005,
        lot_size=10,
        max_inventory=150,
        ref_price=100.50,
        base_vol_annual=0.044,
    ),
    InstrumentSpec(
        symbol="GOVT-2Y",
        name="2Y Sovereign Treasury Note",
        sector="SOVEREIGN",
        coupon_bps=680,
        maturity_years=2.0,
        frequency=2,
        day_count="ACT/ACT",
        par_value=100.0,
        tick_size=0.005,
        lot_size=10,
        max_inventory=250,
        ref_price=100.0,
        base_vol_annual=0.025,
    ),
    InstrumentSpec(
        symbol="INFRA-15Y",
        name="15Y Long-Dated Green Infra Bond",
        sector="INFRA_LONG",
        coupon_bps=745,
        maturity_years=15.0,
        frequency=2,
        day_count="ACT/ACT",
        par_value=100.0,
        tick_size=0.005,
        lot_size=5,
        max_inventory=120,
        ref_price=100.0,
        base_vol_annual=0.055,
    ),
]


def round_to_tick(price: float, tick_size: float) -> float:
    return round(round(price / tick_size) * tick_size, 6)


class InstrumentState:
    """Simulates latent fair-value dynamics (OU + jump diffusion), EWMA vol, and L2 depth."""

    def __init__(
        self,
        spec: InstrumentSpec,
        rng: np.random.Generator,
        mean_reversion_kappa: float = 8.0,
    ) -> None:
        self.spec = spec
        self.rng = rng
        self.mean_reversion_kappa = mean_reversion_kappa
        self.fair_value: float = spec.ref_price
        self.anchor_price: float = spec.ref_price
        self.ewma_var_annual: float = spec.base_vol_annual ** 2
        self.short_returns: Deque[float] = deque(maxlen=20)
        self.last_jump_bps: float = 0.0

    def step(self, dt_sec: float, vol_multiplier: float = 1.0) -> Tuple[float, float]:
        effective_dt_years = (dt_sec * 60.0) / (252.0 * 6.5 * 3600.0)
        sigma = self.spec.base_vol_annual * vol_multiplier

        drift = self.mean_reversion_kappa * (self.anchor_price - self.fair_value) * effective_dt_years
        diffusion = self.fair_value * sigma * math.sqrt(effective_dt_years) * float(self.rng.normal())

        jump = 0.0
        jump_prob = min(0.25, 0.035 * vol_multiplier * (dt_sec / 0.1))
        if float(self.rng.random()) < jump_prob:
            jump_bps = (
                float(self.rng.choice([-1.0, 1.0]))
                * float(self.rng.uniform(2.5, 8.0))
                * math.sqrt(vol_multiplier)
            )
            jump = self.fair_value * (jump_bps / 10000.0)
            self.last_jump_bps = jump_bps
        else:
            self.last_jump_bps *= 0.6

        prev = self.fair_value
        self.fair_value = max(25.0, self.fair_value + drift + diffusion + jump)

        log_ret = math.log(self.fair_value / prev)
        self.short_returns.append((self.fair_value - prev) / prev * 10000.0)

        inst_var = (log_ret ** 2) / max(effective_dt_years, 1e-9)
        lam = 0.92
        self.ewma_var_annual = lam * self.ewma_var_annual + (1.0 - lam) * inst_var
        est_vol = math.sqrt(max(self.ewma_var_annual, (self.spec.base_vol_annual * 0.5) ** 2))
        return self.fair_value, est_vol

    def inject_shock(self, bps_jump: float) -> float:
        delta = self.fair_value * (bps_jump / 10000.0)
        self.fair_value = max(25.0, self.fair_value + delta)
        self.last_jump_bps = bps_jump
        self.short_returns.append(bps_jump)
        return self.fair_value

    def momentum_bps(self, window: int = 5) -> float:
        if not self.short_returns:
            return 0.0
        recent = list(self.short_returns)[-window:]
        return float(sum(recent))

    def build_l2_book(self, mm_quote: Optional[QuoteEvent], ts_ms: int) -> OrderBookSnapshot:
        tick = self.spec.tick_size
        base_half = max(tick * 2.0, self.fair_value * 0.00025)
        bids: List[OrderBookLevel] = []
        asks: List[OrderBookLevel] = []

        for lvl in range(1, 6):
            b_px = round_to_tick(self.fair_value - base_half - lvl * tick, tick)
            a_px = round_to_tick(self.fair_value + base_half + lvl * tick, tick)
            b_sz = int(self.spec.lot_size * (1 + lvl) * float(self.rng.uniform(0.8, 1.5)))
            a_sz = int(self.spec.lot_size * (1 + lvl) * float(self.rng.uniform(0.8, 1.5)))
            bids.append(OrderBookLevel(price=b_px, size=b_sz, is_mm_quote=False))
            asks.append(OrderBookLevel(price=a_px, size=a_sz, is_mm_quote=False))

        if mm_quote and mm_quote.status in ("ACTIVE", "THROTTLED", "FROZEN"):
            bids.append(OrderBookLevel(price=mm_quote.bid_price, size=mm_quote.bid_size, is_mm_quote=True))
            asks.append(OrderBookLevel(price=mm_quote.ask_price, size=mm_quote.ask_size, is_mm_quote=True))
            bids.sort(key=lambda x: x.price, reverse=True)
            asks.sort(key=lambda x: x.price)
            bids = bids[:5]
            asks = asks[:5]

        best_bid = bids[0].price
        best_ask = asks[0].price
        mid = round((best_bid + best_ask) / 2.0, 6)
        bid_vol = sum(b.size for b in bids[:3])
        ask_vol = sum(a.size for a in asks[:3])
        imbalance = (bid_vol - ask_vol) / max(1, bid_vol + ask_vol)

        return OrderBookSnapshot(
            symbol=self.spec.symbol,
            fair_value=round(self.fair_value, 6),
            mid_price=mid,
            bids=bids,
            asks=asks,
            imbalance=round(imbalance, 4),
            timestamp_ms=ts_ms,
        )

    def sample_l2_summary(self) -> Tuple[float, float]:
        """Fast equivalent of build_l2_book(mm_quote=None) consuming identical RNG draws."""
        tick = self.spec.tick_size
        base_half = max(tick * 2.0, self.fair_value * 0.00025)
        b1 = round_to_tick(self.fair_value - base_half - tick, tick)
        a1 = round_to_tick(self.fair_value + base_half + tick, tick)
        bid_vol = 0
        ask_vol = 0
        for lvl in range(1, 6):
            b_sz = int(self.spec.lot_size * (1 + lvl) * float(self.rng.uniform(0.8, 1.5)))
            a_sz = int(self.spec.lot_size * (1 + lvl) * float(self.rng.uniform(0.8, 1.5)))
            if lvl <= 3:
                bid_vol += b_sz
                ask_vol += a_sz
        mid = round((b1 + a1) / 2.0, 6)
        imbalance = round((bid_vol - ask_vol) / max(1, bid_vol + ask_vol), 4)
        return mid, imbalance


class MarketSimulator:
    def __init__(
        self,
        specs: Optional[List[InstrumentSpec]] = None,
        seed: int = 42,
        max_inventory_by_symbol: Optional[Dict[str, int]] = None,
        default_max_inventory: int = 150,
        mean_reversion_kappa: float = 8.0,
    ) -> None:
        self.rng = np.random.default_rng(seed)
        raw_specs = specs or DEFAULT_INSTRUMENTS
        self.specs: Dict[str, InstrumentSpec] = {}
        for s in raw_specs:
            cap = (
                max_inventory_by_symbol.get(s.symbol, default_max_inventory)
                if max_inventory_by_symbol is not None
                else s.max_inventory
            )
            self.specs[s.symbol] = s.model_copy(update={"max_inventory": cap})
        self.states: Dict[str, InstrumentState] = {
            sym: InstrumentState(spec, self.rng, mean_reversion_kappa=mean_reversion_kappa)
            for sym, spec in self.specs.items()
        }

    def step_all(self, dt_sec: float, vol_multiplier: float = 1.0) -> Dict[str, Tuple[float, float]]:
        out: Dict[str, Tuple[float, float]] = {}
        for sym, st in self.states.items():
            out[sym] = st.step(dt_sec, vol_multiplier=vol_multiplier)
        return out
