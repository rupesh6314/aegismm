from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Deque, Dict, Iterable, List, Mapping, Optional, Tuple

from .strategy import DEFAULT_SIM_EFFECTIVE_DT_YEARS


class MarketRegime(str, Enum):
    CALM = "CALM"
    NORMAL = "NORMAL"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    PRICE_JUMP = "PRICE_JUMP"
    PREDATOR_FLOW = "PREDATOR_FLOW"
    TOXIC_FLOW = "TOXIC_FLOW"
    LIQUIDITY_STRESS = "LIQUIDITY_STRESS"
    FLASH_CRASH = "FLASH_CRASH"
    EXTREME_CRASH = "EXTREME_CRASH"
    DATA_STALE = "DATA_STALE"


REGIME_SEVERITY: Dict[MarketRegime, int] = {
    MarketRegime.CALM: 0,
    MarketRegime.NORMAL: 1,
    MarketRegime.PREDATOR_FLOW: 2,
    MarketRegime.LIQUIDITY_STRESS: 2,
    MarketRegime.HIGH_VOLATILITY: 3,
    MarketRegime.TOXIC_FLOW: 3,
    MarketRegime.PRICE_JUMP: 4,
    MarketRegime.FLASH_CRASH: 5,
    MarketRegime.EXTREME_CRASH: 6,
    MarketRegime.DATA_STALE: 7,
}


def _clamp01(x: float) -> float:
    if not math.isfinite(x):
        return 0.0
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x


def _linear_ramp(value: float, low: float, high: float) -> float:
    if not math.isfinite(value):
        return 0.0
    if high <= low:
        return 1.0 if value >= high else 0.0
    return _clamp01((value - low) / (high - low))


@dataclass(frozen=True)
class RegimeObservation:
    """Strictly causal market, order-book, fill-markout, and risk observation at decision time."""

    symbol: str
    seq: int
    now_ms: int
    mid_price: float
    vol_annual: float
    base_vol_annual: float
    market_data_age_ms: float
    imbalance: float = 0.0
    spread_bps: Optional[float] = None
    baseline_spread_bps: float = 6.0
    book_depth: Optional[float] = None
    baseline_book_depth: float = 100.0
    update_freq_hz: Optional[float] = None
    expected_update_freq_hz: float = 10.0
    markout_100_bps: Optional[float] = None
    markout_500_bps: Optional[float] = None
    markout_1000_bps: Optional[float] = None
    toxic_fill_rate: Optional[float] = None
    settled_toxic_samples: int = 0
    overdue_unsettled_count: int = 0
    recent_fill_count: int = 0
    recent_same_side_fills: int = 0
    inventory: int = 0
    max_inventory: int = 150
    abs_dv01: float = 0.0
    dv01_budget: float = 5.0
    momentum_bps: float = 0.0


@dataclass(frozen=True)
class RegimeThresholds:
    """Configurable thresholds, hysteresis margins, and minimum regime durations."""

    # Timing & scaling
    effective_dt_years: float = DEFAULT_SIM_EFFECTIVE_DT_YEARS
    expected_tick_ms: float = 100.0
    return_window: int = 12
    short_vol_alpha: float = 0.25
    slow_vol_alpha: float = 0.05
    jump_decay: float = 0.72
    imbalance_alpha: float = 0.35

    # Data staleness & feed rate
    stale_age_warn_ms: float = 350.0
    stale_age_crit_ms: float = 500.0
    stale_freq_ratio_low: float = 0.45
    stale_freq_ratio_crit: float = 0.20

    # Volatility & acceleration
    calm_vol_ratio_max: float = 1.20
    high_vol_ratio_low: float = 1.65
    high_vol_ratio_high: float = 2.60
    vol_accel_low: float = 1.15
    vol_accel_high: float = 2.00

    # Jumps & return shocks (aligned with 0.45 bps tick sigma and aegis.env jump_return_zscore=100)
    jump_z_low: float = 45.0
    jump_z_high: float = 120.0
    jump_ret_bps_low: float = 35.0
    jump_ret_bps_high: float = 160.0
    jump_intensity_low: float = 0.25
    jump_intensity_high: float = 0.85

    # Crash windows (rolling price dislocation + stress corroboration)
    flash_window_move_bps_low: float = 110.0
    flash_window_move_bps_high: float = 260.0
    extreme_window_move_bps_low: float = 450.0
    extreme_window_move_bps_high: float = 1000.0

    # Liquidity stress (spread & depth)
    liq_spread_ratio_low: float = 1.6
    liq_spread_ratio_high: float = 3.2
    liq_depth_ratio_low: float = 0.65
    liq_depth_ratio_crit: float = 0.30

    # Toxicity & predator flow
    toxic_rate_warn: float = 0.25
    toxic_rate_high: float = 0.50
    toxic_min_samples: int = 4
    markout_bad_bps_low: float = -1.2
    markout_bad_bps_high: float = -5.5
    fast_markout_bad_low: float = -0.6
    fast_markout_bad_high: float = -3.0
    predator_imbalance_low: float = 0.42
    predator_imbalance_high: float = 0.82
    predator_age_low_ms: float = 75.0
    predator_age_high_ms: float = 280.0
    predator_cluster_low: int = 2
    predator_cluster_high: int = 5

    # Inventory & DV01 stress contribution
    inv_util_warn: float = 0.50
    inv_util_high: float = 0.85
    dv01_util_warn: float = 0.50
    dv01_util_high: float = 0.90

    # Hysteresis, urgent escalation, and min-duration ticks
    upgrade_hysteresis: float = 0.08
    downgrade_hysteresis: float = 0.14
    peer_hysteresis: float = 0.10
    urgent_override_score: float = 0.68
    enter_confirm_ticks: int = 2
    exit_confirm_ticks: int = 3
    calm_enter_ticks: int = 3
    min_duration_calm: int = 2
    min_duration_normal: int = 2
    min_duration_high_vol: int = 4
    min_duration_jump: int = 3
    min_duration_predator: int = 3
    min_duration_toxic: int = 4
    min_duration_liquidity: int = 3
    min_duration_flash_crash: int = 5
    min_duration_extreme_crash: int = 6
    min_duration_stale: int = 2
    micro_jump_vol_floor_annual: float = 0.0
    per_symbol_base_vol: Dict[str, float] = field(default_factory=dict)

    def min_duration_for(self, regime: MarketRegime) -> int:
        mapping = {
            MarketRegime.CALM: self.min_duration_calm,
            MarketRegime.NORMAL: self.min_duration_normal,
            MarketRegime.HIGH_VOLATILITY: self.min_duration_high_vol,
            MarketRegime.PRICE_JUMP: self.min_duration_jump,
            MarketRegime.PREDATOR_FLOW: self.min_duration_predator,
            MarketRegime.TOXIC_FLOW: self.min_duration_toxic,
            MarketRegime.LIQUIDITY_STRESS: self.min_duration_liquidity,
            MarketRegime.FLASH_CRASH: self.min_duration_flash_crash,
            MarketRegime.EXTREME_CRASH: self.min_duration_extreme_crash,
            MarketRegime.DATA_STALE: self.min_duration_stale,
        }
        return max(1, mapping[regime])


@dataclass(frozen=True)
class RegimeFeatures:
    realized_vol_annual: float
    realized_vol_ratio: float
    reported_vol_ratio: float
    effective_vol_ratio: float
    vol_acceleration: float
    tick_return_bps: float
    window_move_bps: float
    return_zscore: float
    jump_intensity: float
    spread_ratio: float
    depth_ratio: float
    abs_imbalance: float
    ewma_imbalance: float
    update_freq_ratio: float
    market_data_age_ms: float
    worst_markout_bps: Optional[float]
    toxic_rate: Optional[float]
    inv_util_ratio: float
    dv01_util_ratio: float
    telemetry_missing: bool


@dataclass(frozen=True)
class RegimeDecision:
    symbol: str
    seq: int
    now_ms: int
    regime: MarketRegime
    previous_regime: MarketRegime
    raw_candidate_regime: MarketRegime
    confidence: float
    ticks_in_regime: int
    features: RegimeFeatures
    regime_scores: Dict[MarketRegime, float]
    active_signals: Tuple[str, ...]
    transition_reason: str


@dataclass(frozen=True)
class PortfolioRegimeDecision:
    seq: int
    now_ms: int
    regime: MarketRegime
    confidence: float
    portfolio_risk_score: float
    portfolio_dv01_util: float
    mean_inv_util: float
    stressed_symbol_count: int
    critical_symbol_count: int
    stale_symbol_count: int
    regime_counts: Dict[MarketRegime, int]
    by_symbol: Dict[str, RegimeDecision]
    dominant_symbols: Tuple[str, ...]
    summary_reason: str


@dataclass
class _SymbolTrackerState:
    current_regime: MarketRegime = MarketRegime.NORMAL
    ticks_in_regime: int = 0
    candidate_regime: Optional[MarketRegime] = None
    candidate_streak: int = 0
    last_mid: Optional[float] = None
    last_now_ms: Optional[int] = None
    last_seq: Optional[int] = None
    unchanged_mid_streak: int = 0
    fast_var_tick: Optional[float] = None
    slow_var_tick: Optional[float] = None
    ewma_vol_ratio: float = 1.0
    jump_intensity: float = 0.0
    ewma_imbalance: float = 0.0
    ewma_freq_ratio: float = 1.0
    mids: Deque[float] = field(default_factory=lambda: deque(maxlen=16))
    tick_returns_bps: Deque[float] = field(default_factory=lambda: deque(maxlen=16))


class MarketRegimeDetector:
    """
    Causal, multi-signal, hysteresis-stabilized regime detector for fixed-income MM.

    Evaluates 13 observable market, order-book, markout, latency, inventory, and DV01
    signals without look-ahead bias and without inspecting simulated regime/flow labels.
    """

    def __init__(self, thresholds: Optional[RegimeThresholds] = None) -> None:
        self.thresholds = thresholds or RegimeThresholds()
        self._sqrt_dt = math.sqrt(max(1e-12, self.thresholds.effective_dt_years))
        self._states: Dict[str, _SymbolTrackerState] = {}
        self._latest_decisions: Dict[str, RegimeDecision] = {}

    def reset(self, symbol: Optional[str] = None) -> None:
        if symbol is None:
            self._states.clear()
            self._latest_decisions.clear()
        else:
            self._states.pop(symbol, None)
            self._latest_decisions.pop(symbol, None)

    def get_symbol_decision(self, symbol: str) -> Optional[RegimeDecision]:
        return self._latest_decisions.get(symbol)

    def observe(self, obs: RegimeObservation) -> RegimeDecision:
        th = self.thresholds
        st = self._states.get(obs.symbol)
        if st is None:
            st = _SymbolTrackerState(
                mids=deque(maxlen=max(4, th.return_window)),
                tick_returns_bps=deque(maxlen=max(4, th.return_window)),
            )
            self._states[obs.symbol] = st

        prev_regime = st.current_regime

        # Fail-closed handling of invalid/non-finite numeric values -> DATA_STALE
        finite_core = (
            math.isfinite(obs.mid_price)
            and obs.mid_price > 0.0
            and math.isfinite(obs.vol_annual)
            and obs.vol_annual >= 0.0
            and math.isfinite(obs.base_vol_annual)
            and obs.base_vol_annual > 0.0
            and math.isfinite(obs.market_data_age_ms)
            and obs.market_data_age_ms >= 0.0
        )

        # 1. Causal return & volatility features
        tick_ret_bps = 0.0
        tick_ret = 0.0
        if finite_core and st.last_mid is not None and st.last_mid > 0.0:
            tick_ret = (obs.mid_price - st.last_mid) / st.last_mid
            tick_ret_bps = tick_ret * 10000.0
            if abs(obs.mid_price - st.last_mid) <= 1e-12:
                st.unchanged_mid_streak += 1
            else:
                st.unchanged_mid_streak = 0
        elif not finite_core:
            st.unchanged_mid_streak += 1

        if finite_core:
            st.mids.append(obs.mid_price)
            st.tick_returns_bps.append(tick_ret_bps)
            st.last_mid = obs.mid_price

        raw_base = th.per_symbol_base_vol.get(obs.symbol, obs.base_vol_annual)
        base_vol = max(1e-6, math.hypot(raw_base, th.micro_jump_vol_floor_annual))
        tick_sigma = max(1e-7, base_vol * self._sqrt_dt)
        ret_z = abs(tick_ret) / tick_sigma if finite_core and st.last_mid is not None else 0.0

        # Fast vs slow EWMA realized tick variance (strictly causal)
        sq_ret = tick_ret * tick_ret
        base_var = tick_sigma * tick_sigma
        if st.fast_var_tick is None or st.slow_var_tick is None:
            st.fast_var_tick = max(base_var, sq_ret)
            st.slow_var_tick = base_var
        elif st.last_mid is not None and len(st.mids) >= 2:
            st.fast_var_tick = (1.0 - th.short_vol_alpha) * st.fast_var_tick + th.short_vol_alpha * sq_ret
            st.slow_var_tick = (1.0 - th.slow_vol_alpha) * st.slow_var_tick + th.slow_vol_alpha * sq_ret

        realized_fast_vol_annual = math.sqrt(max(0.0, st.fast_var_tick)) / self._sqrt_dt
        realized_slow_vol_annual = math.sqrt(max(1e-18, st.slow_var_tick)) / self._sqrt_dt
        realized_vol_ratio = realized_fast_vol_annual / base_vol
        scaled_realized_ratio = realized_vol_ratio * 0.22
        reported_vol_ratio = (obs.vol_annual / base_vol) if finite_core else 1.0
        st.ewma_vol_ratio = 0.65 * st.ewma_vol_ratio + 0.35 * max(reported_vol_ratio, scaled_realized_ratio)
        effective_vol_ratio = max(reported_vol_ratio, scaled_realized_ratio, st.ewma_vol_ratio)

        # Short-term volatility acceleration: fast realized vs slow realized + step surge (both dimensionless)
        realized_accel = realized_fast_vol_annual / max(1e-6, realized_slow_vol_annual)
        reported_accel = reported_vol_ratio / max(0.5, st.ewma_vol_ratio)
        vol_acceleration = max(reported_accel, realized_accel)

        # Rolling price excursion / window dislocation (peak-to-last + net excursion)
        if len(st.mids) >= 2:
            hi = max(st.mids)
            lo = min(st.mids)
            cur = st.mids[-1]
            drop_from_hi_bps = ((hi - cur) / max(1e-9, hi)) * 10000.0
            rally_from_lo_bps = ((cur - lo) / max(1e-9, lo)) * 10000.0
            range_bps = ((hi - lo) / max(1e-9, lo)) * 10000.0
            window_move_bps = max(abs(tick_ret_bps), drop_from_hi_bps, rally_from_lo_bps, 0.7 * range_bps)
        else:
            window_move_bps = abs(tick_ret_bps)

        # Causal jump intensity EWMA
        jump_impulse = max(
            _linear_ramp(ret_z, th.jump_z_low, th.jump_z_high),
            _linear_ramp(abs(tick_ret_bps), th.jump_ret_bps_low, th.jump_ret_bps_high),
        )
        st.jump_intensity = th.jump_decay * st.jump_intensity + (1.0 - th.jump_decay) * jump_impulse
        jump_intensity = max(st.jump_intensity, jump_impulse * 0.9)

        # 2. Update frequency & staleness
        obs_freq_ratio = 1.0
        explicit_freq = False
        if obs.update_freq_hz is not None and math.isfinite(obs.update_freq_hz):
            obs_freq_ratio = max(0.0, obs.update_freq_hz) / max(0.1, obs.expected_update_freq_hz)
            explicit_freq = True
        elif st.last_now_ms is not None:
            dt_ms = max(1.0, float(obs.now_ms - st.last_now_ms))
            expected_ms = max(1.0, th.expected_tick_ms)
            obs_freq_ratio = min(1.5, expected_ms / dt_ms)
        st.ewma_freq_ratio = 0.55 * st.ewma_freq_ratio + 0.45 * obs_freq_ratio
        eff_freq_ratio = min(st.ewma_freq_ratio, obs_freq_ratio) if explicit_freq else st.ewma_freq_ratio
        st.last_now_ms = obs.now_ms
        st.last_seq = obs.seq

        age_ms = obs.market_data_age_ms if (finite_core and math.isfinite(obs.market_data_age_ms)) else 99999.0

        # 3. Order-book liquidity & imbalance
        telemetry_missing = False
        if obs.spread_bps is not None and math.isfinite(obs.spread_bps) and obs.spread_bps >= 0.0:
            spread_ratio = obs.spread_bps / max(0.5, obs.baseline_spread_bps)
        else:
            spread_ratio = 1.0
            telemetry_missing = True

        if obs.book_depth is not None and math.isfinite(obs.book_depth) and obs.book_depth >= 0.0:
            depth_ratio = obs.book_depth / max(1.0, obs.baseline_book_depth)
        else:
            depth_ratio = 1.0
            telemetry_missing = True

        abs_imb = _clamp01(abs(obs.imbalance)) if math.isfinite(obs.imbalance) else 0.0
        st.ewma_imbalance = (1.0 - th.imbalance_alpha) * st.ewma_imbalance + th.imbalance_alpha * (
            obs.imbalance if math.isfinite(obs.imbalance) else 0.0
        )
        abs_ewma_imb = _clamp01(abs(st.ewma_imbalance))

        # 4. Markout & toxicity telemetry (missing telemetry never earns healthy discount)
        markouts = [
            m
            for m in (obs.markout_100_bps, obs.markout_500_bps, obs.markout_1000_bps)
            if m is not None and math.isfinite(m)
        ]
        worst_markout = min(markouts) if markouts else None
        markout_500 = obs.markout_500_bps if (obs.markout_500_bps is not None and math.isfinite(obs.markout_500_bps)) else None
        markout_100 = obs.markout_100_bps if (obs.markout_100_bps is not None and math.isfinite(obs.markout_100_bps)) else None

        toxic_rate: Optional[float] = None
        if obs.toxic_fill_rate is not None and math.isfinite(obs.toxic_fill_rate) and obs.settled_toxic_samples > 0:
            toxic_rate = _clamp01(obs.toxic_fill_rate)
        elif obs.overdue_unsettled_count > 0:
            telemetry_missing = True

        # 5. Inventory & DV01 exposure
        inv_util = _clamp01(abs(obs.inventory) / max(1, obs.max_inventory))
        dv01_util = _clamp01(abs(obs.abs_dv01) / max(1e-6, obs.dv01_budget)) if math.isfinite(obs.abs_dv01) else 1.0

        features = RegimeFeatures(
            realized_vol_annual=realized_fast_vol_annual,
            realized_vol_ratio=realized_vol_ratio,
            reported_vol_ratio=reported_vol_ratio,
            effective_vol_ratio=effective_vol_ratio,
            vol_acceleration=vol_acceleration,
            tick_return_bps=tick_ret_bps,
            window_move_bps=window_move_bps,
            return_zscore=ret_z,
            jump_intensity=jump_intensity,
            spread_ratio=spread_ratio,
            depth_ratio=depth_ratio,
            abs_imbalance=abs_imb,
            ewma_imbalance=st.ewma_imbalance,
            update_freq_ratio=eff_freq_ratio,
            market_data_age_ms=age_ms,
            worst_markout_bps=worst_markout,
            toxic_rate=toxic_rate,
            inv_util_ratio=inv_util,
            dv01_util_ratio=dv01_util,
            telemetry_missing=telemetry_missing,
        )

        scores, active_signals = self._score_regimes(
            obs=obs,
            f=features,
            finite_core=finite_core,
            markout_100=markout_100,
            markout_500=markout_500,
            abs_ewma_imb=abs_ewma_imb,
        )

        # Select best candidate using score, breaking near-ties conservatively by severity
        raw_candidate = max(
            MarketRegime,
            key=lambda r: (round(scores[r], 6), REGIME_SEVERITY[r]),
        )

        new_regime, ticks_in_regime, reason = self._apply_hysteresis(
            st=st,
            scores=scores,
            raw_candidate=raw_candidate,
            active_signals=active_signals,
        )
        confidence = _clamp01(scores[new_regime])

        decision = RegimeDecision(
            symbol=obs.symbol,
            seq=obs.seq,
            now_ms=obs.now_ms,
            regime=new_regime,
            previous_regime=prev_regime,
            raw_candidate_regime=raw_candidate,
            confidence=round(confidence, 4),
            ticks_in_regime=ticks_in_regime,
            features=features,
            regime_scores={r: round(scores[r], 4) for r in MarketRegime},
            active_signals=tuple(active_signals),
            transition_reason=reason,
        )
        self._latest_decisions[obs.symbol] = decision
        return decision

    def evaluate_portfolio(
        self,
        *,
        seq: int,
        now_ms: int,
        symbol_decisions: Optional[Mapping[str, RegimeDecision]] = None,
        portfolio_dv01: float = 0.0,
        portfolio_dv01_limit: float = 25.0,
    ) -> PortfolioRegimeDecision:
        decisions = dict(symbol_decisions if symbol_decisions is not None else self._latest_decisions)
        if not decisions:
            return PortfolioRegimeDecision(
                seq=seq,
                now_ms=now_ms,
                regime=MarketRegime.NORMAL,
                confidence=0.5,
                portfolio_risk_score=0.0,
                portfolio_dv01_util=0.0,
                mean_inv_util=0.0,
                stressed_symbol_count=0,
                critical_symbol_count=0,
                stale_symbol_count=0,
                regime_counts={r: 0 for r in MarketRegime},
                by_symbol={},
                dominant_symbols=(),
                summary_reason="NO_ACTIVE_SYMBOLS",
            )

        counts: Dict[MarketRegime, int] = {r: 0 for r in MarketRegime}
        for d in decisions.values():
            counts[d.regime] += 1

        n = len(decisions)
        port_dv01_util = _clamp01(abs(portfolio_dv01) / max(1e-6, portfolio_dv01_limit))
        mean_inv_util = sum(d.features.inv_util_ratio for d in decisions.values()) / n

        stale_syms = [s for s, d in decisions.items() if d.regime == MarketRegime.DATA_STALE]
        ext_syms = [s for s, d in decisions.items() if d.regime == MarketRegime.EXTREME_CRASH]
        flash_syms = [s for s, d in decisions.items() if d.regime == MarketRegime.FLASH_CRASH]
        jump_syms = [s for s, d in decisions.items() if d.regime == MarketRegime.PRICE_JUMP]
        stressed_syms = [
            s
            for s, d in decisions.items()
            if REGIME_SEVERITY[d.regime] >= REGIME_SEVERITY[MarketRegime.PREDATOR_FLOW]
        ]
        critical_syms = [
            s
            for s, d in decisions.items()
            if d.regime in (MarketRegime.EXTREME_CRASH, MarketRegime.FLASH_CRASH, MarketRegime.PRICE_JUMP, MarketRegime.DATA_STALE)
        ]

        # DV01/inventory-weighted severity aggregation
        weighted_sev = 0.0
        total_w = 0.0
        for d in decisions.values():
            w = 1.0 + 2.0 * d.features.dv01_util_ratio + d.features.inv_util_ratio
            weighted_sev += w * (REGIME_SEVERITY[d.regime] / 7.0) * max(0.35, d.confidence)
            total_w += w
        portfolio_risk_score = _clamp01((weighted_sev / max(1e-9, total_w)) + 0.15 * port_dv01_util)

        # Determine portfolio-level regime via systemic breadth + critical escalation
        if len(stale_syms) >= max(2, (n + 1) // 2) or (len(stale_syms) == n):
            port_regime = MarketRegime.DATA_STALE
            dom = tuple(stale_syms)
            conf = sum(decisions[s].confidence for s in stale_syms) / len(stale_syms)
            reason = f"SYSTEMIC_DATA_STALE ({len(stale_syms)}/{n} bonds stale)"
        elif ext_syms and (len(ext_syms) >= 2 or len(ext_syms) + len(flash_syms) >= 2 or port_dv01_util >= 0.45):
            port_regime = MarketRegime.EXTREME_CRASH
            dom = tuple(ext_syms)
            conf = max(decisions[s].confidence for s in ext_syms)
            reason = f"PORTFOLIO_EXTREME_CRASH across {len(ext_syms)}/{n} bonds"
        elif flash_syms and (len(flash_syms) + len(ext_syms) >= 2 or decisions[flash_syms[0]].confidence >= 0.72):
            port_regime = MarketRegime.FLASH_CRASH
            dom = tuple(flash_syms + ext_syms)
            conf = max(decisions[s].confidence for s in dom)
            reason = f"PORTFOLIO_FLASH_CRASH ({len(dom)}/{n} bonds crashing)"
        elif len(jump_syms) >= 2 or (jump_syms and decisions[jump_syms[0]].confidence >= 0.78):
            port_regime = MarketRegime.PRICE_JUMP
            dom = tuple(jump_syms)
            conf = max(decisions[s].confidence for s in jump_syms)
            reason = f"PORTFOLIO_PRICE_JUMP ({len(jump_syms)}/{n} bonds jumping)"
        else:
            # Non-crash regime consensus weighted by confidence & DV01 exposure
            non_calm_scores: Dict[MarketRegime, float] = {r: 0.0 for r in MarketRegime}
            for d in decisions.values():
                w = 1.0 + d.features.dv01_util_ratio + 0.5 * d.features.inv_util_ratio
                non_calm_scores[d.regime] += w * max(0.3, d.confidence)
            if len(stale_syms) > 0 and len(stale_syms) < max(2, (n + 1) // 2):
                # Isolated single-symbol staleness shouldn't declare whole portfolio DATA_STALE
                non_calm_scores[MarketRegime.DATA_STALE] *= 0.25
            port_regime = max(MarketRegime, key=lambda r: (non_calm_scores[r], REGIME_SEVERITY[r]))
            dom = tuple(s for s, d in decisions.items() if d.regime == port_regime) or tuple(stressed_syms[:3])
            conf = _clamp01(non_calm_scores[port_regime] / max(1e-9, sum(non_calm_scores.values())))
            if port_regime == MarketRegime.CALM and port_dv01_util >= 0.65:
                port_regime = MarketRegime.NORMAL
                reason = f"ELEVATED_PORTFOLIO_DV01 ({port_dv01_util:.0%}) overrides CALM -> NORMAL"
            else:
                reason = f"CONSENSUS_{port_regime.value} ({len(dom)}/{n} bonds)"

        return PortfolioRegimeDecision(
            seq=seq,
            now_ms=now_ms,
            regime=port_regime,
            confidence=round(conf, 4),
            portfolio_risk_score=round(portfolio_risk_score, 4),
            portfolio_dv01_util=round(port_dv01_util, 4),
            mean_inv_util=round(mean_inv_util, 4),
            stressed_symbol_count=len(stressed_syms),
            critical_symbol_count=len(critical_syms),
            stale_symbol_count=len(stale_syms),
            regime_counts=counts,
            by_symbol=decisions,
            dominant_symbols=dom,
            summary_reason=reason,
        )

    def _score_regimes(
        self,
        *,
        obs: RegimeObservation,
        f: RegimeFeatures,
        finite_core: bool,
        markout_100: Optional[float],
        markout_500: Optional[float],
        abs_ewma_imb: float,
    ) -> Tuple[Dict[MarketRegime, float], List[str]]:
        th = self.thresholds
        signals: List[str] = []

        # --- Sub-scores in [0, 1] ---
        age_warn_s = _linear_ramp(f.market_data_age_ms, th.stale_age_warn_ms, th.stale_age_crit_ms * 1.3)
        age_crit_s = _linear_ramp(f.market_data_age_ms, th.stale_age_crit_ms * 0.96, th.stale_age_crit_ms * 1.18)
        freq_drop_s = _clamp01(
            (th.stale_freq_ratio_low - f.update_freq_ratio) / max(1e-6, th.stale_freq_ratio_low - th.stale_freq_ratio_crit)
        )
        vol_s = _linear_ramp(f.effective_vol_ratio, th.high_vol_ratio_low, th.high_vol_ratio_high)
        vol_accel_s = _linear_ramp(f.vol_acceleration, th.vol_accel_low, th.vol_accel_high)
        jump_z_s = _linear_ramp(f.return_zscore, th.jump_z_low, th.jump_z_high)
        jump_ret_s = _linear_ramp(abs(f.tick_return_bps), th.jump_ret_bps_low, th.jump_ret_bps_high)
        jump_int_s = _linear_ramp(f.jump_intensity, th.jump_intensity_low, th.jump_intensity_high)
        flash_move_s = _linear_ramp(f.window_move_bps, th.flash_window_move_bps_low, th.flash_window_move_bps_high)
        ext_move_s = _linear_ramp(f.window_move_bps, th.extreme_window_move_bps_low, th.extreme_window_move_bps_high)

        spread_s = _linear_ramp(f.spread_ratio, th.liq_spread_ratio_low, th.liq_spread_ratio_high)
        depth_drop_s = _clamp01(
            (th.liq_depth_ratio_low - f.depth_ratio) / max(1e-6, th.liq_depth_ratio_low - th.liq_depth_ratio_crit)
        )
        imb_s = _linear_ramp(max(f.abs_imbalance, abs_ewma_imb), th.predator_imbalance_low, th.predator_imbalance_high)

        tox_rate_s = 0.0
        if f.toxic_rate is not None and obs.settled_toxic_samples >= th.toxic_min_samples:
            tox_rate_s = _linear_ramp(f.toxic_rate, th.toxic_rate_warn, th.toxic_rate_high)
        elif obs.overdue_unsettled_count > 0:
            tox_rate_s = _clamp01(0.18 * obs.overdue_unsettled_count)

        worst_mo_s = (
            _clamp01((th.markout_bad_bps_low - f.worst_markout_bps) / max(1e-6, abs(th.markout_bad_bps_high - th.markout_bad_bps_low)))
            if f.worst_markout_bps is not None
            else 0.0
        )
        mo500_bad_s = (
            _clamp01((th.markout_bad_bps_low - markout_500) / max(1e-6, abs(th.markout_bad_bps_high - th.markout_bad_bps_low)))
            if markout_500 is not None
            else 0.0
        )
        mo100_bad_s = (
            _clamp01((th.fast_markout_bad_low - markout_100) / max(1e-6, abs(th.fast_markout_bad_high - th.fast_markout_bad_low)))
            if markout_100 is not None
            else 0.0
        )
        lat_pred_s = _linear_ramp(f.market_data_age_ms, th.predator_age_low_ms, th.predator_age_high_ms)
        cluster_s = _linear_ramp(float(obs.recent_same_side_fills), float(th.predator_cluster_low), float(th.predator_cluster_high))
        mom_s = _linear_ramp(abs(obs.momentum_bps), 6.0, 28.0)

        inv_stress_s = _linear_ramp(f.inv_util_ratio, th.inv_util_warn, th.inv_util_high)
        dv01_stress_s = _linear_ramp(f.dv01_util_ratio, th.dv01_util_warn, th.dv01_util_high)
        risk_stress_s = max(inv_stress_s, dv01_stress_s)

        # --- Multi-signal gate helpers (avoid single-signal false alarms) ---
        if not finite_core:
            stale_score = 1.0
            signals.append("NON_FINITE_TELEMETRY")
        else:
            corrob_stale = max(freq_drop_s, 0.7 * float(obs.overdue_unsettled_count > 0), age_crit_s)
            raw_stale = 0.50 * age_warn_s + 0.50 * corrob_stale
            # Require either critical age (corroborated by stale threshold) OR age_warn + drop in freq
            if age_crit_s >= 0.15 or (age_warn_s >= 0.12 and freq_drop_s >= 0.25) or (freq_drop_s >= 0.70 and age_warn_s >= 0.10):
                stale_score = _clamp01(max(raw_stale, 0.72 * age_crit_s + 0.28 * freq_drop_s))
            else:
                stale_score = 0.0
        if stale_score >= 0.45:
            signals.append(f"AGE={f.market_data_age_ms:.0f}ms")

        # EXTREME_CRASH: severe cumulative dislocation + volatility/jump + book/adverse/risk corroboration
        ext_corrob = max(vol_s, jump_int_s, jump_z_s)
        ext_micro = max(depth_drop_s, spread_s, worst_mo_s, imb_s, risk_stress_s)
        if ext_move_s >= 0.20 and (ext_corrob >= 0.35 or ext_micro >= 0.45):
            extreme_score = _clamp01(0.55 * ext_move_s + 0.27 * ext_corrob + 0.18 * ext_micro)
        else:
            extreme_score = 0.0
        if extreme_score >= 0.45:
            signals.append(f"EXTREME_MOVE={f.window_move_bps:.0f}bps")

        # FLASH_CRASH: rapid large move + volatility/imbalance/depth/risk stress
        flash_corrob = max(vol_s, vol_accel_s, jump_int_s, imb_s, depth_drop_s, risk_stress_s)
        if flash_move_s >= 0.25 and flash_corrob >= 0.30:
            flash_score = _clamp01(0.52 * flash_move_s + 0.28 * max(vol_s, jump_z_s) + 0.20 * max(imb_s, depth_drop_s, risk_stress_s))
        else:
            flash_score = 0.0
        if flash_score >= 0.45:
            signals.append(f"FLASH_MOVE={f.window_move_bps:.0f}bps")

        # PRICE_JUMP: discontinuous shock z-score / single-tick return + vol accel/jump intensity
        # Suppress PRICE_JUMP when sustained systemic crash (FLASH_CRASH / EXTREME_CRASH) dominates
        jump_primary = max(jump_z_s, jump_ret_s)
        jump_corrob = max(vol_accel_s, jump_int_s, spread_s, imb_s)
        if jump_primary >= 0.30 and abs(f.tick_return_bps) >= 22.0 and jump_corrob >= 0.20:
            raw_jump = _clamp01(0.50 * jump_primary + 0.30 * jump_int_s + 0.20 * max(vol_accel_s, spread_s))
            crash_suppress = _clamp01(1.0 - 0.60 * max(flash_score, extreme_score))
            jump_score = _clamp01(raw_jump * crash_suppress)
        else:
            jump_score = 0.0
        if jump_score >= 0.45:
            signals.append(f"JUMP_Z={f.return_zscore:.1f}")

        # HIGH_VOLATILITY: sustained vol elevation + acceleration / return variability / risk
        # Suppress when systemic crash (FLASH_CRASH / EXTREME_CRASH) dominates
        vol_corrob = max(vol_accel_s, jump_int_s * 0.7, spread_s * 0.7, risk_stress_s * 0.8, 0.75 * _linear_ramp(abs(f.tick_return_bps), 12.0, 50.0))
        if vol_s >= 0.22 and (vol_corrob >= 0.20 or f.realized_vol_ratio >= th.high_vol_ratio_low * 0.95):
            raw_hv = _clamp01(0.58 * vol_s + 0.24 * vol_accel_s + 0.18 * max(spread_s, risk_stress_s, _linear_ramp(abs(f.tick_return_bps), 10.0, 45.0)))
            high_vol_score = _clamp01(raw_hv * (1.0 - 0.50 * max(flash_score, extreme_score)))
        else:
            high_vol_score = 0.0
        if high_vol_score >= 0.45:
            signals.append(f"VOL_RATIO={f.effective_vol_ratio:.2f}")

        # TOXIC_FLOW: settled toxic rate + adverse markouts (+500/+1000ms) + fill clustering / risk
        tox_evidence = max(tox_rate_s, mo500_bad_s)
        tox_corrob = max(worst_mo_s, imb_s, cluster_s, risk_stress_s, vol_s * 0.7)
        if tox_evidence >= 0.25 and tox_corrob >= 0.25:
            toxic_score = _clamp01(0.45 * max(tox_rate_s, 0.85 * mo500_bad_s) + 0.35 * max(mo500_bad_s, worst_mo_s) + 0.20 * max(imb_s, cluster_s, risk_stress_s))
        else:
            toxic_score = 0.0
        if toxic_score >= 0.45:
            signals.append(f"TOX_RATE={(f.toxic_rate or 0.0):.0%}")

        # PREDATOR_FLOW: pre-settlement / latency-arbitrage pressure (imbalance + fast markout / clustering / lag / momentum)
        pred_signals_active = sum(
            1
            for s in (imb_s, max(lat_pred_s, mom_s), max(mo100_bad_s, cluster_s))
            if s >= 0.25
        )
        if pred_signals_active >= 2:
            predator_score = _clamp01(0.38 * imb_s + 0.32 * max(mo100_bad_s, cluster_s) + 0.30 * max(lat_pred_s, mom_s))
        else:
            predator_score = 0.0
        if predator_score >= 0.45:
            signals.append(f"IMB={f.abs_imbalance:.2f}")

        # LIQUIDITY_STRESS: spread widening + book depth depletion (+ optional imbalance / frequency drop)
        if spread_s >= 0.25 and depth_drop_s >= 0.25:
            liquidity_score = _clamp01(0.46 * spread_s + 0.40 * depth_drop_s + 0.14 * max(imb_s, freq_drop_s))
        else:
            liquidity_score = 0.0
        if liquidity_score >= 0.45:
            signals.append(f"SPREAD_R={f.spread_ratio:.2f}_DEPTH_R={f.depth_ratio:.2f}")

        # CALM vs NORMAL: requires corroborated quietness and NO missing core liquidity metrics blocking verification
        calm_vol_ok = _clamp01(1.0 - _linear_ramp(f.effective_vol_ratio, 1.02, th.calm_vol_ratio_max + 0.15))
        calm_tox_ok = _clamp01(1.0 - max(tox_rate_s, worst_mo_s, mo100_bad_s))
        calm_book_ok = _clamp01(1.0 - max(spread_s, depth_drop_s, 0.7 * imb_s))
        calm_risk_ok = _clamp01(1.0 - max(inv_stress_s, dv01_stress_s))
        calm_fresh_ok = _clamp01(1.0 - _linear_ramp(f.market_data_age_ms, 40.0, 140.0))
        max_hostile = max(
            stale_score,
            extreme_score,
            flash_score,
            jump_score,
            high_vol_score,
            toxic_score,
            predator_score,
            liquidity_score,
        )
        if max_hostile < 0.35 and finite_core and f.market_data_age_ms <= 120.0 and obs.overdue_unsettled_count == 0:
            raw_calm = (
                0.34 * calm_vol_ok
                + 0.22 * calm_book_ok
                + 0.18 * calm_tox_ok
                + 0.14 * calm_risk_ok
                + 0.12 * calm_fresh_ok
            )
            # Calm requires volatility & book liquidity to be genuinely quiet (prevent elevated vol from masquerading as CALM)
            calm_gate = min(calm_vol_ok, 0.35 + 0.65 * calm_book_ok, 0.40 + 0.60 * calm_tox_ok)
            calm_score = _clamp01(raw_calm * (0.35 + 0.65 * calm_gate))
            if f.telemetry_missing:
                # Missing book/markout telemetry caps CALM below NORMAL so we do not assume blind quietness
                calm_score *= 0.78
        else:
            calm_score = 0.0

        # NORMAL: healthy fallback when non-critical and either mild activity or unconfirmed CALM
        normal_base = _clamp01(0.74 - 0.65 * max_hostile)
        if max_hostile < 0.55 and finite_core and f.market_data_age_ms < th.stale_age_warn_ms:
            normal_score = max(0.32, normal_base)
        else:
            normal_score = _clamp01(normal_base * 0.5)

        scores: Dict[MarketRegime, float] = {
            MarketRegime.CALM: calm_score,
            MarketRegime.NORMAL: normal_score,
            MarketRegime.HIGH_VOLATILITY: high_vol_score,
            MarketRegime.PRICE_JUMP: jump_score,
            MarketRegime.PREDATOR_FLOW: predator_score,
            MarketRegime.TOXIC_FLOW: toxic_score,
            MarketRegime.LIQUIDITY_STRESS: liquidity_score,
            MarketRegime.FLASH_CRASH: flash_score,
            MarketRegime.EXTREME_CRASH: extreme_score,
            MarketRegime.DATA_STALE: stale_score,
        }
        return scores, signals

    def _apply_hysteresis(
        self,
        *,
        st: _SymbolTrackerState,
        scores: Mapping[MarketRegime, float],
        raw_candidate: MarketRegime,
        active_signals: List[str],
    ) -> Tuple[MarketRegime, int, str]:
        th = self.thresholds
        cur = st.current_regime

        if raw_candidate == cur:
            st.candidate_regime = None
            st.candidate_streak = 0
            st.ticks_in_regime += 1
            return cur, st.ticks_in_regime, f"HOLD_{cur.value}"

        cur_sev = REGIME_SEVERITY[cur]
        cand_sev = REGIME_SEVERITY[raw_candidate]
        cur_score = scores[cur]
        cand_score = scores[raw_candidate]
        min_dur = th.min_duration_for(cur)

        # Track consecutive confirmation ticks for the same candidate regime
        if st.candidate_regime == raw_candidate:
            st.candidate_streak += 1
        else:
            st.candidate_regime = raw_candidate
            st.candidate_streak = 1

        # Critical emergency override: DATA_STALE, EXTREME_CRASH, FLASH_CRASH, PRICE_JUMP
        critical_targets = (
            MarketRegime.DATA_STALE,
            MarketRegime.EXTREME_CRASH,
            MarketRegime.FLASH_CRASH,
            MarketRegime.PRICE_JUMP,
        )
        if raw_candidate in critical_targets and cand_score >= th.urgent_override_score:
            st.current_regime = raw_candidate
            st.ticks_in_regime = 1
            st.candidate_regime = None
            st.candidate_streak = 0
            sig_txt = ",".join(active_signals) if active_signals else raw_candidate.value
            return raw_candidate, 1, f"URGENT_ESCALATION {cur.value}->{raw_candidate.value} ({sig_txt})"

        # Determine confirmation ticks & hysteresis margin by direction
        if cand_sev > cur_sev:
            needed_margin = th.upgrade_hysteresis
            needed_streak = th.enter_confirm_ticks
            dur_ok = True  # Upgrades can preempt once confirmed with hysteresis margin
        elif cand_sev < cur_sev:
            needed_margin = th.downgrade_hysteresis
            needed_streak = th.calm_enter_ticks if raw_candidate == MarketRegime.CALM else th.exit_confirm_ticks
            dur_ok = st.ticks_in_regime >= min_dur
        else:
            needed_margin = th.peer_hysteresis
            needed_streak = th.enter_confirm_ticks
            dur_ok = st.ticks_in_regime >= min_dur

        margin_ok = (cand_score - cur_score) >= needed_margin
        streak_ok = st.candidate_streak >= needed_streak

        if dur_ok and margin_ok and streak_ok:
            st.current_regime = raw_candidate
            st.ticks_in_regime = 1
            st.candidate_regime = None
            st.candidate_streak = 0
            sig_txt = ",".join(active_signals) if active_signals else raw_candidate.value
            return raw_candidate, 1, f"TRANSITION {cur.value}->{raw_candidate.value} ({sig_txt})"

        st.ticks_in_regime += 1
        block_reasons: List[str] = []
        if not dur_ok:
            block_reasons.append(f"min_dur {st.ticks_in_regime - 1}/{min_dur}")
        if not margin_ok:
            block_reasons.append(f"hyst {cand_score - cur_score:+.2f}<{needed_margin:.2f}")
        if not streak_ok:
            block_reasons.append(f"confirm {st.candidate_streak}/{needed_streak}")
        return cur, st.ticks_in_regime, f"HYSTERESIS_HOLD {cur.value} (cand={raw_candidate.value}: {'; '.join(block_reasons)})"


def build_calibrated_regime_thresholds(
    instruments: Optional[Mapping[str, object]] = None,
) -> RegimeThresholds:
    """
    Phase 3G calibrated regime thresholds normalizing against per-instrument
    micro-jump baseline variance so calm/normal markets hold HIGH_VOLATILITY false
    positives below 5% without dulling crash or volatility escalation.
    """
    per_sym: Dict[str, float] = {}
    if instruments:
        for sym, spec in instruments.items():
            bvol = getattr(spec, "base_vol_annual", None)
            if isinstance(bvol, (int, float)) and math.isfinite(float(bvol)) and float(bvol) > 0.0:
                per_sym[sym] = float(bvol)
    return RegimeThresholds(
        micro_jump_vol_floor_annual=0.112,
        per_symbol_base_vol=per_sym,
        high_vol_ratio_low=1.75,
        high_vol_ratio_high=2.75,
        calm_vol_ratio_max=1.35,
    )
