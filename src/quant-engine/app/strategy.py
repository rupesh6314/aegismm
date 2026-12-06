from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import math
from typing import Dict, Optional

from .market_sim import round_to_tick
from .models import CounterpartyType, InstrumentSpec, QuoteEvent, Side
from .quoter import AvellanedaStoikovQuoter

DEFAULT_SIM_EFFECTIVE_DT_YEARS: float = (0.1 * 60.0) / (252.0 * 6.5 * 3600.0)


@dataclass(frozen=True)
class MarketSnapshot:
    seq: int
    symbol: str
    spec: InstrumentSpec
    true_fair_value: float
    perceived_fair_value: float
    mid_price: float
    vol_annual: float
    imbalance: float
    perceived_source_ts_ms: int
    now_ms: int
    adaptive_spread_mult: float = 1.0
    halted: bool = False
    freeze_quotes: bool = False


@dataclass(frozen=True)
class StrategyFill:
    symbol: str
    side: Side
    fill_price: float
    quantity: int
    mid_price_at_fill: float
    counterparty_type: CounterpartyType


@dataclass(frozen=True)
class DetectorDecision:
    paused: bool
    spread_mult: float
    triggered_jump: bool
    triggered_vol: bool
    return_zscore: float
    smoothed_vol_ratio: float


class JumpVolatilityDetector:
    """Real-time return z-score and smoothed EWMA volatility ratio jump detector with cooldown."""

    def __init__(
        self,
        *,
        vol_ratio_trigger: float = 2.8,
        return_zscore_trigger: float = 100.0,
        pause_ticks: int = 3,
        cooldown_ticks: int = 10,
        widen_mult: float = 2.5,
        effective_dt_years: float = DEFAULT_SIM_EFFECTIVE_DT_YEARS,
    ) -> None:
        self.vol_ratio_trigger = vol_ratio_trigger
        self.return_zscore_trigger = return_zscore_trigger
        self.pause_ticks = max(0, pause_ticks)
        self.cooldown_ticks = max(1, cooldown_ticks)
        self.widen_mult = max(1.0, widen_mult)
        self._sqrt_dt = math.sqrt(max(1e-12, effective_dt_years))

        self._prev_mid: Dict[str, float] = {}
        self._smooth_vol_ratio: Dict[str, float] = {}
        self._pause_rem: Dict[str, int] = {}
        self._cool_rem: Dict[str, int] = {}
        self.jump_triggers: int = 0
        self.vol_triggers: int = 0

    def observe(
        self,
        *,
        symbol: str,
        mid_price: float,
        vol_annual: float,
        base_vol_annual: float,
    ) -> DetectorDecision:
        prev = self._prev_mid.get(symbol)
        self._prev_mid[symbol] = mid_price

        z_score = 0.0
        if prev is not None and prev > 0.0 and mid_price > 0.0:
            tick_sigma = max(1e-7, base_vol_annual * self._sqrt_dt)
            z_score = abs((mid_price - prev) / prev) / tick_sigma

        raw_vr = vol_annual / max(1e-6, base_vol_annual)
        prev_smooth = self._smooth_vol_ratio.get(symbol, 1.0)
        smooth_vr = 0.85 * prev_smooth + 0.15 * raw_vr
        self._smooth_vol_ratio[symbol] = smooth_vr

        triggered_jump = False
        triggered_vol = False
        pause_rem = self._pause_rem.get(symbol, 0)
        cool_rem = self._cool_rem.get(symbol, 0)

        if z_score >= self.return_zscore_trigger:
            if pause_rem == 0:
                self.jump_triggers += 1
            triggered_jump = True
            pause_rem = self.pause_ticks
            cool_rem = self.cooldown_ticks
        elif smooth_vr >= self.vol_ratio_trigger and cool_rem == 0:
            self.vol_triggers += 1
            triggered_vol = True
            cool_rem = self.cooldown_ticks

        if pause_rem > 0:
            self._pause_rem[symbol] = pause_rem - 1
            self._cool_rem[symbol] = cool_rem
            return DetectorDecision(
                paused=True,
                spread_mult=self.widen_mult,
                triggered_jump=triggered_jump,
                triggered_vol=triggered_vol,
                return_zscore=z_score,
                smoothed_vol_ratio=smooth_vr,
            )

        self._pause_rem[symbol] = 0
        spread_mult = 1.0
        if cool_rem > 0:
            frac = cool_rem / self.cooldown_ticks
            spread_mult = 1.0 + (self.widen_mult - 1.0) * frac
            self._cool_rem[symbol] = cool_rem - 1
        else:
            self._cool_rem[symbol] = 0

        return DetectorDecision(
            paused=False,
            spread_mult=spread_mult,
            triggered_jump=triggered_jump,
            triggered_vol=triggered_vol,
            return_zscore=z_score,
            smoothed_vol_ratio=smooth_vr,
        )


class MarketMakingStrategy(ABC):
    """Minimal agent strategy interface shared by AegisMM and baselines."""

    name: str

    @abstractmethod
    def on_market_data(self, snapshot: MarketSnapshot) -> None:
        """Consume latest market observation before deciding on a quote."""

    @abstractmethod
    def quote(self) -> Optional[QuoteEvent]:
        """Emit bid/ask QuoteEvent for the most recent snapshot, or None if suppressed."""

    @abstractmethod
    def on_fill(self, fill: StrategyFill) -> None:
        """Update strategy inventory/state after an accepted fill."""


class AegisMMStrategy(MarketMakingStrategy):
    """Wraps AvellanedaStoikovQuoter with frozen jump/vol-spike detector & toxicity widening."""

    name = "AegisMM"

    def __init__(
        self,
        *,
        gamma: float = 0.3,
        kappa: float = 25.0,
        horizon_years: float = 0.00005,
        inv_throttle_ratio: float = 0.85,
        inv_soft_skew_ratio: float = 0.5,
        jump_vol_ratio_trigger: float = 2.8,
        jump_return_zscore_trigger: float = 100.0,
        jump_pause_ticks: int = 3,
        jump_cooldown_ticks: int = 10,
        jump_widen_mult: float = 2.5,
        enable_jump_detector: bool = True,
        quoter: Optional[AvellanedaStoikovQuoter] = None,
        include_bond_analytics: bool = True,
    ) -> None:
        self._include_bond_analytics = include_bond_analytics
        self._enable_jump_detector = enable_jump_detector
        self.detector = JumpVolatilityDetector(
            vol_ratio_trigger=jump_vol_ratio_trigger,
            return_zscore_trigger=jump_return_zscore_trigger,
            pause_ticks=jump_pause_ticks,
            cooldown_ticks=jump_cooldown_ticks,
            widen_mult=jump_widen_mult,
        )
        self._quoter = quoter or AvellanedaStoikovQuoter(
            gamma=gamma,
            kappa=kappa,
            horizon_years=horizon_years,
            inv_throttle_ratio=inv_throttle_ratio,
            inv_soft_skew_ratio=inv_soft_skew_ratio,
        )
        self._inventories: Dict[str, int] = {}
        self._last_snapshot: Optional[MarketSnapshot] = None
        self._last_decision: Optional[DetectorDecision] = None

    def get_inventory(self, symbol: str) -> int:
        return self._inventories.get(symbol, 0)

    def on_market_data(self, snapshot: MarketSnapshot) -> None:
        self._last_snapshot = snapshot
        if self._enable_jump_detector:
            self._last_decision = self.detector.observe(
                symbol=snapshot.symbol,
                mid_price=snapshot.mid_price,
                vol_annual=snapshot.vol_annual,
                base_vol_annual=snapshot.spec.base_vol_annual,
            )
        else:
            self._last_decision = None

    def quote(self) -> Optional[QuoteEvent]:
        snap = self._last_snapshot
        if snap is None:
            return None
        if self._last_decision is not None and self._last_decision.paused:
            return None
        jump_mult = self._last_decision.spread_mult if self._last_decision is not None else 1.0
        eff_mult = max(snap.adaptive_spread_mult, jump_mult)
        inv = self._inventories.get(snap.symbol, 0)
        return self._quoter.compute_quote(
            spec=snap.spec,
            seq=snap.seq,
            true_fair_value=snap.true_fair_value,
            perceived_fair_value=snap.perceived_fair_value,
            vol_annual=snap.vol_annual,
            inventory=inv,
            perceived_source_ts_ms=snap.perceived_source_ts_ms,
            now_ms=snap.now_ms,
            imbalance=snap.imbalance,
            adaptive_spread_mult=eff_mult,
            halted=snap.halted,
            freeze_quotes=snap.freeze_quotes,
            include_bond_analytics=self._include_bond_analytics,
        )

    def on_fill(self, fill: StrategyFill) -> None:
        signed = fill.quantity if fill.side == Side.BUY else -fill.quantity
        self._inventories[fill.symbol] = self._inventories.get(fill.symbol, 0) + signed


class NaiveFixedSpreadStrategy(MarketMakingStrategy):
    """Baseline 1: Constant half-spread around perceived mid, no inventory skew or defenses."""

    name = "NaiveFixedSpread"

    def __init__(self, fixed_half_spread_bps: float = 3.5, *, fast_construct: bool = False) -> None:
        self._half_spread_bps = fixed_half_spread_bps
        self._fast_construct = fast_construct
        self._inventories: Dict[str, int] = {}
        self._last_snapshot: Optional[MarketSnapshot] = None

    def get_inventory(self, symbol: str) -> int:
        return self._inventories.get(symbol, 0)

    def on_market_data(self, snapshot: MarketSnapshot) -> None:
        self._last_snapshot = snapshot

    def quote(self) -> Optional[QuoteEvent]:
        snap = self._last_snapshot
        if snap is None:
            return None
        spec = snap.spec
        half = max(spec.tick_size, snap.perceived_fair_value * (self._half_spread_bps / 10000.0))
        bid_px = round_to_tick(snap.perceived_fair_value - half, spec.tick_size)
        ask_px = round_to_tick(snap.perceived_fair_value + half, spec.tick_size)
        if ask_px <= bid_px:
            ask_px = round_to_tick(bid_px + spec.tick_size, spec.tick_size)
        mid = 0.5 * (bid_px + ask_px)
        spread_bps = ((ask_px - bid_px) / max(1e-6, mid)) * 10000.0
        inv = self._inventories.get(spec.symbol, 0)
        if self._fast_construct:
            return QuoteEvent.model_construct(
                quote_id=f"naive-{snap.seq}-{spec.symbol}",
                seq=snap.seq,
                symbol=spec.symbol,
                bid_price=bid_px,
                ask_price=ask_px,
                bid_size=spec.lot_size,
                ask_size=spec.lot_size,
                bid_ytm_pct=0.0,
                ask_ytm_pct=0.0,
                fair_ytm_pct=0.0,
                unit_dv01=0.0,
                position_dv01=0.0,
                reservation_price=round(snap.perceived_fair_value, 6),
                fair_value=round(snap.true_fair_value, 6),
                perceived_fair_value=round(snap.perceived_fair_value, 6),
                spread_bps=round(spread_bps, 4),
                inventory=inv,
                volatility_annual=round(snap.vol_annual, 6),
                quote_age_ms=float(max(0, snap.now_ms - snap.perceived_source_ts_ms)),
                quote_issued_ts_ms=snap.perceived_source_ts_ms,
                status="ACTIVE",
                ts_ms=snap.now_ms,
            )
        return QuoteEvent(
            seq=snap.seq,
            symbol=spec.symbol,
            bid_price=bid_px,
            ask_price=ask_px,
            bid_size=spec.lot_size,
            ask_size=spec.lot_size,
            bid_ytm_pct=0.0,
            ask_ytm_pct=0.0,
            fair_ytm_pct=0.0,
            unit_dv01=0.0,
            position_dv01=0.0,
            reservation_price=round(snap.perceived_fair_value, 6),
            fair_value=round(snap.true_fair_value, 6),
            perceived_fair_value=round(snap.perceived_fair_value, 6),
            spread_bps=round(spread_bps, 4),
            inventory=inv,
            volatility_annual=round(snap.vol_annual, 6),
            quote_age_ms=float(max(0, snap.now_ms - snap.perceived_source_ts_ms)),
            quote_issued_ts_ms=snap.perceived_source_ts_ms,
            status="ACTIVE",
            ts_ms=snap.now_ms,
        )

    def on_fill(self, fill: StrategyFill) -> None:
        signed = fill.quantity if fill.side == Side.BUY else -fill.quantity
        self._inventories[fill.symbol] = self._inventories.get(fill.symbol, 0) + signed


class NaiveWithGuardsStrategy(NaiveFixedSpreadStrategy):
    """Baseline 3: Fixed spread + Gateway-matched limits (stale-quote, asset cap, notional, drawdown)."""

    name = "NaiveWithGuards"

    def __init__(
        self,
        *,
        fixed_half_spread_bps: float = 3.5,
        max_quote_age_ms: float = 500.0,
        fast_construct: bool = False,
    ) -> None:
        super().__init__(fixed_half_spread_bps=fixed_half_spread_bps, fast_construct=fast_construct)
        self._max_quote_age_ms = max_quote_age_ms

    def quote(self) -> Optional[QuoteEvent]:
        snap = self._last_snapshot
        if snap is None or snap.halted:
            return None
        quote_age_ms = float(max(0, snap.now_ms - snap.perceived_source_ts_ms))
        if quote_age_ms > self._max_quote_age_ms:
            return None
        q = super().quote()
        if q is None:
            return None
        inv = self._inventories.get(snap.symbol, 0)
        cap = snap.spec.max_inventory
        bid_sz = 0 if inv >= cap else q.bid_size
        ask_sz = 0 if inv <= -cap else q.ask_size
        if bid_sz == 0 and ask_sz == 0:
            return None
        if bid_sz != q.bid_size or ask_sz != q.ask_size:
            return q.model_copy(update={"bid_size": bid_sz, "ask_size": ask_sz, "status": "THROTTLED"})
        return q


class ASNoDefenseStrategy(MarketMakingStrategy):
    """Baseline 2 (ablation): Avellaneda-Stoikov without toxicity widening or gateway adaptive defenses."""

    def __init__(
        self,
        *,
        gamma: float = 0.3,
        kappa: float = 25.0,
        horizon_years: float = 0.00005,
        enable_kill_switch: bool = False,
        name: Optional[str] = None,
        include_bond_analytics: bool = True,
    ) -> None:
        self._include_bond_analytics = include_bond_analytics
        self.enable_kill_switch = enable_kill_switch
        self.name = name or ("AS_NoDefense_KillSwitch" if enable_kill_switch else "AS_NoDefense")
        self._quoter = AvellanedaStoikovQuoter(
            gamma=gamma,
            kappa=kappa,
            horizon_years=horizon_years,
            inv_throttle_ratio=10.0,
            inv_soft_skew_ratio=10.0,
        )
        self._inventories: Dict[str, int] = {}
        self._last_snapshot: Optional[MarketSnapshot] = None

    def get_inventory(self, symbol: str) -> int:
        return self._inventories.get(symbol, 0)

    def on_market_data(self, snapshot: MarketSnapshot) -> None:
        self._last_snapshot = snapshot

    def quote(self) -> Optional[QuoteEvent]:
        snap = self._last_snapshot
        if snap is None:
            return None
        inv = self._inventories.get(snap.symbol, 0)
        return self._quoter.compute_quote(
            spec=snap.spec,
            seq=snap.seq,
            true_fair_value=snap.true_fair_value,
            perceived_fair_value=snap.perceived_fair_value,
            vol_annual=snap.vol_annual,
            inventory=inv,
            perceived_source_ts_ms=snap.perceived_source_ts_ms,
            now_ms=snap.now_ms,
            imbalance=snap.imbalance,
            adaptive_spread_mult=1.0,
            halted=snap.halted if self.enable_kill_switch else False,
            freeze_quotes=False,
            include_bond_analytics=self._include_bond_analytics,
        )

    def on_fill(self, fill: StrategyFill) -> None:
        signed = fill.quantity if fill.side == Side.BUY else -fill.quantity
        self._inventories[fill.symbol] = self._inventories.get(fill.symbol, 0) + signed


class ASSimpleCircuitBreakerStrategy(ASNoDefenseStrategy):
    """Baseline 4: Avellaneda-Stoikov without toxicity widening + simple volatility-spike pause."""

    def __init__(
        self,
        *,
        gamma: float = 0.3,
        kappa: float = 25.0,
        horizon_years: float = 0.00005,
        vol_spike_mult: float = 2.2,
        include_bond_analytics: bool = True,
    ) -> None:
        super().__init__(
            gamma=gamma,
            kappa=kappa,
            horizon_years=horizon_years,
            enable_kill_switch=False,
            name="AS_SimpleCircuitBreaker",
            include_bond_analytics=include_bond_analytics,
        )
        self._vol_spike_mult = vol_spike_mult

    def quote(self) -> Optional[QuoteEvent]:
        snap = self._last_snapshot
        if snap is None:
            return None
        if snap.vol_annual > snap.spec.base_vol_annual * self._vol_spike_mult:
            return None
        return super().quote()
