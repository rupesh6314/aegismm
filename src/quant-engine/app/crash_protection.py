from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Deque, Dict, Mapping, Optional, Tuple

from .bond_analytics import compute_bond_risk_metrics
from .models import BondRiskMetrics, InstrumentSpec, Side
from .strategy import DEFAULT_SIM_EFFECTIVE_DT_YEARS


class DefensiveAction(str, Enum):
    NORMAL = "NORMAL"
    WIDEN_QUOTES = "WIDEN_QUOTES"
    REDUCE_QUOTE_SIZE = "REDUCE_QUOTE_SIZE"
    WITHDRAW_RISK_INCREASING_QUOTES = "WITHDRAW_RISK_INCREASING_QUOTES"
    RISK_REDUCTION_ONLY = "RISK_REDUCTION_ONLY"
    EMERGENCY_HALT = "EMERGENCY_HALT"


DEFENSIVE_SEVERITY: Dict[DefensiveAction, int] = {
    DefensiveAction.NORMAL: 0,
    DefensiveAction.WIDEN_QUOTES: 1,
    DefensiveAction.REDUCE_QUOTE_SIZE: 2,
    DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES: 3,
    DefensiveAction.RISK_REDUCTION_ONLY: 4,
    DefensiveAction.EMERGENCY_HALT: 5,
}


def _clamp01(x: float) -> float:
    if not math.isfinite(x):
        return 0.0
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x


def _ramp(val: float, low: float, high: float) -> float:
    if not math.isfinite(val):
        return 0.0
    if high <= low:
        return 1.0 if val >= high else 0.0
    return _clamp01((val - low) / (high - low))


@dataclass(frozen=True)
class CrashProtectionConfig:
    """
    Isolated configuration for Phase 3E flash-crash and inventory protection.
    Preserves existing aegis.env limits (never relaxes notional, inventory, or drawdown caps).
    """

    # Bounded causal windows
    window_ticks: int = 20
    effective_dt_years: float = DEFAULT_SIM_EFFECTIVE_DT_YEARS
    expected_tick_ms: float = 100.0
    fast_vol_alpha: float = 0.35
    slow_vol_alpha: float = 0.08

    # Flash-crash & dislocation thresholds (multi-signal)
    gap_jump_bps_low: float = 45.0
    gap_jump_bps_high: float = 180.0
    persistent_move_bps_low: float = 110.0
    persistent_move_bps_high: float = 340.0
    extreme_move_bps_low: float = 450.0
    extreme_move_bps_high: float = 1000.0
    vol_accel_warn: float = 1.45
    vol_accel_crit: float = 2.60
    spread_ratio_warn: float = 1.65
    spread_ratio_crit: float = 3.20
    depth_ratio_warn: float = 0.65
    depth_ratio_crit: float = 0.25
    reversion_relief_ratio: float = 0.30

    # Market-data freshness
    max_quote_age_ms: float = 500.0
    warn_quote_age_ms: float = 300.0
    max_clock_skew_ms: float = 250.0

    # Inventory & fixed-income DV01 limits (aligned <= aegis.env)
    default_max_inventory: int = 150
    max_notional_exposure: float = 55000.0
    max_drawdown_pct: float = 0.15
    symbol_dv01_budget: float = 5.0
    portfolio_dv01_budget: float = 25.0
    inv_warn_ratio: float = 0.55
    inv_withdraw_ratio: float = 0.85
    dv01_warn_ratio: float = 0.55
    dv01_withdraw_ratio: float = 0.88
    concentration_hhi_warn: float = 0.48
    concentration_share_crit: float = 0.65

    # Systemic contagion thresholds
    systemic_min_symbols: int = 2
    systemic_dv01_share: float = 0.35

    # Recovery & hysteresis
    downgrade_hysteresis: float = 0.12
    stabilize_confirm_ticks: int = 3
    crash_recovery_confirm_ticks: int = 5
    min_dwell_widen: int = 2
    min_dwell_reduce_size: int = 2
    min_dwell_withdraw: int = 3
    min_dwell_risk_reduction: int = 4
    min_dwell_emergency_halt: int = 5

    def min_dwell_for(self, action: DefensiveAction) -> int:
        return {
            DefensiveAction.NORMAL: 1,
            DefensiveAction.WIDEN_QUOTES: self.min_dwell_widen,
            DefensiveAction.REDUCE_QUOTE_SIZE: self.min_dwell_reduce_size,
            DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES: self.min_dwell_withdraw,
            DefensiveAction.RISK_REDUCTION_ONLY: self.min_dwell_risk_reduction,
            DefensiveAction.EMERGENCY_HALT: self.min_dwell_emergency_halt,
        }[action]


@dataclass(frozen=True)
class CrashObservationInput:
    """Strictly causal observable state for a single instrument at tick decision time."""

    spec: InstrumentSpec
    seq: int
    now_ms: int
    mid_price: float
    vol_annual: float
    inventory: int
    market_data_age_ms: float
    source_ts_ms: Optional[int] = None
    spread_bps: Optional[float] = None
    baseline_spread_bps: float = 6.0
    book_depth: Optional[float] = None
    baseline_book_depth: float = 100.0
    imbalance: float = 0.0
    update_freq_hz: Optional[float] = None
    expected_update_freq_hz: float = 10.0


@dataclass(frozen=True)
class CrashDiagnostics:
    tick_return_bps: float
    window_move_bps: float
    signed_cascade_bps: float
    vol_acceleration: float
    jump_score: float
    crash_persistence_score: float
    liquidity_stress_score: float
    freshness_ok: bool
    is_temporary_jump: bool
    inv_util_ratio: float
    unit_dv01: float
    position_dv01: float
    abs_dv01: float
    dv01_util_ratio: float
    position_notional: float
    wrong_way_exposure: bool
    corroborating_signals: int


@dataclass(frozen=True)
class SymbolProtectionDecision:
    symbol: str
    seq: int
    now_ms: int
    action: DefensiveAction
    previous_action: DefensiveAction
    raw_target_action: DefensiveAction
    allow_risk_increasing: bool
    allow_risk_reducing: bool
    spread_mult: float
    risk_increasing_size_mult: float
    risk_reducing_size_mult: float
    ticks_in_state: int
    stabilize_streak: int
    diagnostics: CrashDiagnostics
    reason_codes: Tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class PortfolioProtectionDecision:
    seq: int
    now_ms: int
    portfolio_action: DefensiveAction
    systemic_crash_active: bool
    current_drawdown_pct: float
    gateway_halted: bool
    portfolio_gross_notional: float
    notional_util_ratio: float
    portfolio_net_dv01: float
    portfolio_gross_dv01: float
    dv01_util_ratio: float
    dv01_hhi: float
    max_symbol_dv01_share: float
    dominant_dv01_symbol: Optional[str]
    crashing_symbols: Tuple[str, ...]
    stale_symbols: Tuple[str, ...]
    by_symbol: Dict[str, SymbolProtectionDecision]
    reason_codes: Tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Side
    quantity: int
    price: float


@dataclass(frozen=True)
class OrderProtectionVerdict:
    symbol: str
    side: Side
    requested_qty: int
    approved_qty: int
    allowed: bool
    is_risk_reducing: bool
    is_risk_increasing: bool
    post_inventory: int
    post_position_dv01: float
    active_defensive_state: DefensiveAction
    reason_code: str
    explanation: str


@dataclass
class _SymbolCrashState:
    current_action: DefensiveAction = DefensiveAction.NORMAL
    ticks_in_state: int = 0
    stabilize_streak: int = 0
    last_mid: Optional[float] = None
    last_now_ms: Optional[int] = None
    fast_var_tick: Optional[float] = None
    slow_var_tick: Optional[float] = None
    same_dir_run: int = 0
    last_sign: int = 0
    mids: Deque[float] = field(default_factory=lambda: deque(maxlen=20))
    returns_bps: Deque[float] = field(default_factory=lambda: deque(maxlen=20))
    latest_spec: Optional[InstrumentSpec] = None
    latest_decision: Optional[SymbolProtectionDecision] = None


class CrashAndInventoryProtector:
    """
    Causal Phase 3E flash-crash & inventory/DV01 concentration protection engine.

    Independently testable; enforces multi-signal crash detection, temporary jump vs.
    persistent cascade discrimination, signed inventory + bond DV01 risk controls,
    systemic cross-asset escalation, risk-reducing order preservation, and hysteresis recovery.
    """

    def __init__(
        self,
        config: Optional[CrashProtectionConfig] = None,
        *,
        include_bond_analytics: bool = True,
    ) -> None:
        self.config = config or CrashProtectionConfig()
        self._include_bond_analytics = include_bond_analytics
        self._base_risk_cache: Dict[str, BondRiskMetrics] = {}
        self._sqrt_dt = math.sqrt(max(1e-12, self.config.effective_dt_years))
        self._states: Dict[str, _SymbolCrashState] = {}
        self._last_portfolio_decision: Optional[PortfolioProtectionDecision] = None
        self._portfolio_action: DefensiveAction = DefensiveAction.NORMAL
        self._portfolio_ticks_in_state: int = 0
        self._portfolio_stabilize_streak: int = 0

    def _risk_metrics(self, spec: InstrumentSpec, price: float, inventory: int) -> BondRiskMetrics:
        if self._include_bond_analytics:
            return compute_bond_risk_metrics(spec, price, inventory)
        base = self._base_risk_cache.get(spec.symbol)
        if base is None:
            base = compute_bond_risk_metrics(spec, spec.ref_price, 0)
            self._base_risk_cache[spec.symbol] = base
        pos_dv01 = round(inventory * base.unit_dv01, 4)
        return BondRiskMetrics(
            symbol=spec.symbol,
            clean_price=round(price, 6),
            ytm_pct=base.ytm_pct,
            macaulay_duration=base.macaulay_duration,
            modified_duration=base.modified_duration,
            unit_dv01=base.unit_dv01,
            inventory=inventory,
            position_dv01=pos_dv01,
            abs_dv01=round(abs(pos_dv01), 4),
        )

    def _bond_dv01(self, spec: InstrumentSpec, price: float, inventory: int) -> Tuple[float, float]:
        r = self._risk_metrics(spec, price, inventory)
        return r.unit_dv01, r.position_dv01

    def reset(self, symbol: Optional[str] = None) -> None:
        if symbol is None:
            self._states.clear()
            self._last_portfolio_decision = None
            self._portfolio_action = DefensiveAction.NORMAL
            self._portfolio_ticks_in_state = 0
            self._portfolio_stabilize_streak = 0
        else:
            self._states.pop(symbol, None)

    def _get_state(self, symbol: str) -> _SymbolCrashState:
        st = self._states.get(symbol)
        if st is None:
            st = _SymbolCrashState(
                mids=deque(maxlen=max(6, self.config.window_ticks)),
                returns_bps=deque(maxlen=max(6, self.config.window_ticks)),
            )
            self._states[symbol] = st
        return st

    def observe_symbol(self, obs: CrashObservationInput) -> SymbolProtectionDecision:
        cfg = self.config
        st = self._get_state(obs.spec.symbol)
        st.latest_spec = obs.spec
        prev_action = st.current_action
        reasons: list[str] = []

        # 1. Fail-closed numeric & freshness check
        skew_ms = (
            float(obs.source_ts_ms - obs.now_ms)
            if obs.source_ts_ms is not None
            else 0.0
        )
        valid_nums = (
            math.isfinite(obs.mid_price)
            and obs.mid_price > 0.0
            and math.isfinite(obs.vol_annual)
            and obs.vol_annual >= 0.0
            and math.isfinite(obs.market_data_age_ms)
            and obs.market_data_age_ms >= 0.0
            and math.isfinite(obs.imbalance)
            and math.isfinite(skew_ms)
            and obs.spec.max_inventory > 0
        )
        opt_valid = all(
            v is None or (math.isfinite(v) and v >= 0.0)
            for v in (obs.spread_bps, obs.book_depth, obs.update_freq_hz)
        )
        age_ok = (
            valid_nums
            and obs.market_data_age_ms <= cfg.max_quote_age_ms
            and skew_ms <= cfg.max_clock_skew_ms
        )
        freshness_ok = valid_nums and opt_valid and age_ok

        # Causal return & persistent cascade kinematics
        tick_ret = 0.0
        tick_ret_bps = 0.0
        if valid_nums and st.last_mid is not None and st.last_mid > 0.0:
            tick_ret = (obs.mid_price - st.last_mid) / st.last_mid
            tick_ret_bps = tick_ret * 10000.0
            cur_sign = 1 if tick_ret_bps > 2.0 else (-1 if tick_ret_bps < -2.0 else 0)
            if cur_sign != 0 and cur_sign == st.last_sign:
                st.same_dir_run += 1
            elif cur_sign != 0:
                st.same_dir_run = 1
                st.last_sign = cur_sign
        if valid_nums:
            st.mids.append(obs.mid_price)
            st.returns_bps.append(tick_ret_bps)
            st.last_mid = obs.mid_price
            st.last_now_ms = obs.now_ms

        base_vol = max(1e-6, obs.spec.base_vol_annual)
        tick_sigma = max(1e-7, base_vol * self._sqrt_dt)
        base_var = tick_sigma * tick_sigma
        sq_ret = tick_ret * tick_ret
        if st.fast_var_tick is None or st.slow_var_tick is None:
            st.fast_var_tick = max(base_var, sq_ret)
            st.slow_var_tick = base_var
        elif len(st.mids) >= 2:
            st.fast_var_tick = (1.0 - cfg.fast_vol_alpha) * st.fast_var_tick + cfg.fast_vol_alpha * sq_ret
            st.slow_var_tick = (1.0 - cfg.slow_vol_alpha) * st.slow_var_tick + cfg.slow_vol_alpha * sq_ret

        fast_vol_ann = math.sqrt(max(0.0, st.fast_var_tick)) / self._sqrt_dt
        slow_vol_ann = math.sqrt(max(1e-18, st.slow_var_tick)) / self._sqrt_dt
        vol_accel = max(
            fast_vol_ann / max(1e-6, slow_vol_ann),
            (obs.vol_annual / base_vol) / max(1.0, (slow_vol_ann / base_vol) * 0.5),
        )

        # Window excursion, net cascade, and reversion detection (jump vs persistent crash)
        partial_reversion_ratio = 0.0
        if len(st.mids) >= 2:
            hi = max(st.mids)
            lo = min(st.mids)
            start_px = st.mids[0]
            cur_px = st.mids[-1]
            drop_from_hi_bps = ((hi - cur_px) / max(1e-9, hi)) * 10000.0
            rally_from_lo_bps = ((cur_px - lo) / max(1e-9, lo)) * 10000.0
            net_move_bps = ((cur_px - start_px) / max(1e-9, start_px)) * 10000.0
            peak_move_bps = max(abs(drop_from_hi_bps), abs(rally_from_lo_bps), ((hi - lo) / max(1e-9, lo)) * 10000.0)
            window_move_bps = max(abs(tick_ret_bps), drop_from_hi_bps, rally_from_lo_bps)
            signed_cascade_bps = -drop_from_hi_bps if drop_from_hi_bps >= rally_from_lo_bps else rally_from_lo_bps
            if peak_move_bps > 15.0:
                partial_reversion_ratio = _clamp01(1.0 - abs(net_move_bps) / max(1e-6, peak_move_bps))
        else:
            window_move_bps = abs(tick_ret_bps)
            signed_cascade_bps = tick_ret_bps

        # Jump vs persistent crash scoring
        gap_s = _ramp(abs(tick_ret_bps), cfg.gap_jump_bps_low, cfg.gap_jump_bps_high)
        cascade_s = _ramp(window_move_bps, cfg.persistent_move_bps_low, cfg.persistent_move_bps_high)
        extreme_s = _ramp(window_move_bps, cfg.extreme_move_bps_low, cfg.extreme_move_bps_high)
        vol_acc_s = _ramp(vol_accel, cfg.vol_accel_warn, cfg.vol_accel_crit)

        spread_s = (
            _ramp(obs.spread_bps / max(0.5, obs.baseline_spread_bps), cfg.spread_ratio_warn, cfg.spread_ratio_crit)
            if obs.spread_bps is not None and math.isfinite(obs.spread_bps)
            else 0.0
        )
        depth_s = (
            _clamp01((cfg.depth_ratio_warn - (obs.book_depth / max(1.0, obs.baseline_book_depth))) / max(1e-6, cfg.depth_ratio_warn - cfg.depth_ratio_crit))
            if obs.book_depth is not None and math.isfinite(obs.book_depth)
            else 0.0
        )
        liq_stress_s = _clamp01(max(spread_s, depth_s, 0.5 * (spread_s + depth_s)))

        # Distinguish temporary isolated jump from persistent multi-tick crash
        multi_tick_cascade = st.same_dir_run >= 2 and window_move_bps >= cfg.persistent_move_bps_low
        reverted_jump = (
            gap_s < 0.85
            and extreme_s == 0.0
            and st.same_dir_run <= 1
            and (partial_reversion_ratio >= cfg.reversion_relief_ratio or abs(signed_cascade_bps) < cfg.persistent_move_bps_low)
        )
        is_temp_jump = (gap_s >= 0.25 or len(st.returns_bps) >= 2 and max(abs(r) for r in st.returns_bps) >= cfg.gap_jump_bps_low) and not multi_tick_cascade and extreme_s == 0.0 and not (cascade_s >= 0.45 and liq_stress_s >= 0.45)

        if multi_tick_cascade:
            persistence_s = _clamp01(0.65 * cascade_s + 0.35 * max(vol_acc_s, liq_stress_s))
        elif reverted_jump:
            persistence_s = _clamp01(0.25 * cascade_s)
        else:
            persistence_s = _clamp01(0.50 * cascade_s + 0.30 * max(vol_acc_s, liq_stress_s) + 0.20 * gap_s)

        # 2. Fixed-income DV01 & signed inventory stress
        eff_mid = obs.mid_price if valid_nums else obs.spec.ref_price
        risk = self._risk_metrics(obs.spec, eff_mid, obs.inventory)
        max_inv = max(1, obs.spec.max_inventory)
        inv_util = _clamp01(abs(obs.inventory) / max_inv)
        dv01_util = _clamp01(risk.abs_dv01 / max(1e-6, cfg.symbol_dv01_budget))
        pos_notional = abs(obs.inventory) * eff_mid

        # Wrong-way exposure: LONG when price crashing down, or SHORT when price squeezing up
        wrong_way = (obs.inventory > 0 and signed_cascade_bps < -45.0) or (obs.inventory < 0 and signed_cascade_bps > 45.0)

        # Corroboration count across independent non-single-threshold signals
        corrob = sum(
            1
            for s in (
                cascade_s,
                vol_acc_s,
                liq_stress_s,
                _ramp(abs(obs.imbalance) if math.isfinite(obs.imbalance) else 0.0, 0.45, 0.85),
                1.0 if wrong_way and max(inv_util, dv01_util) >= 0.40 else 0.0,
            )
            if s >= 0.35
        )

        # 3. Map multi-signal state -> raw_target_action
        if not freshness_ok:
            raw_target = DefensiveAction.EMERGENCY_HALT
            reasons.append("STALE_OR_INVALID_TELEMETRY")
        elif extreme_s >= 0.40 and (corrob >= 2 or window_move_bps >= cfg.extreme_move_bps_high * 0.85):
            raw_target = DefensiveAction.EMERGENCY_HALT
            reasons.append(f"EXTREME_CRASH_{window_move_bps:.0f}BPS")
        elif (
            (persistence_s >= 0.48 and corrob >= 2)
            or (cascade_s >= 0.65 and corrob >= 2)
            or (wrong_way and max(inv_util, dv01_util) >= 0.55 and max(cascade_s, vol_acc_s) >= 0.35)
        ):
            raw_target = DefensiveAction.RISK_REDUCTION_ONLY
            reasons.append(f"FLASH_CRASH_PERSISTENT_{window_move_bps:.0f}BPS")
            if wrong_way:
                reasons.append("WRONG_WAY_INVENTORY")
        elif max(inv_util, dv01_util) >= max(cfg.inv_withdraw_ratio, cfg.dv01_withdraw_ratio) or (
            liq_stress_s >= 0.65 and max(gap_s, vol_acc_s, inv_util) >= 0.35
        ):
            raw_target = DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES
            reasons.append("INV_DV01_OR_LIQ_WITHDRAW")
        elif is_temp_jump or liq_stress_s >= 0.40 or max(inv_util, dv01_util) >= cfg.inv_warn_ratio:
            raw_target = DefensiveAction.REDUCE_QUOTE_SIZE
            if is_temp_jump:
                reasons.append("TEMP_JUMP_WATCH")
            if liq_stress_s >= 0.40:
                reasons.append("LIQUIDITY_DETERIORATION")
            if max(inv_util, dv01_util) >= cfg.inv_warn_ratio:
                reasons.append("ELEVATED_INV_OR_DV01")
        elif vol_acc_s >= 0.25 or spread_s >= 0.25 or (valid_nums and obs.market_data_age_ms > cfg.warn_quote_age_ms):
            raw_target = DefensiveAction.WIDEN_QUOTES
            reasons.append("EARLY_STRESS_WIDEN")
        else:
            raw_target = DefensiveAction.NORMAL

        # Overall severity scalar for hysteresis margin check
        stress_scalar = _clamp01(
            max(
                extreme_s,
                persistence_s,
                liq_stress_s * 0.85,
                max(inv_util, dv01_util) * 0.85,
                vol_acc_s * 0.70,
                0.0 if freshness_ok else 1.0,
            )
        )

        # 4. Hysteresis & minimum recovery dwell state machine
        new_action, ticks_in_state, stab_streak, trans_note = self._apply_state_machine(
            st=st,
            raw_target=raw_target,
            freshness_ok=freshness_ok,
            stress_scalar=stress_scalar,
            is_systemic_context=False,
        )
        if trans_note:
            reasons.append(trans_note)

        decision = self._build_symbol_decision(
            obs=obs,
            prev_action=prev_action,
            raw_target=raw_target,
            new_action=new_action,
            ticks_in_state=ticks_in_state,
            stab_streak=stab_streak,
            freshness_ok=freshness_ok,
            tick_ret_bps=tick_ret_bps,
            window_move_bps=window_move_bps,
            signed_cascade_bps=signed_cascade_bps,
            vol_accel=vol_accel,
            gap_s=gap_s,
            persistence_s=persistence_s,
            liq_stress_s=liq_stress_s,
            is_temp_jump=is_temp_jump,
            inv_util=inv_util,
            risk=risk,
            dv01_util=dv01_util,
            pos_notional=pos_notional,
            wrong_way=wrong_way,
            corrob=corrob,
            reasons=tuple(reasons) or ("HEALTHY_NORMAL",),
        )
        st.latest_decision = decision
        return decision

    def _apply_state_machine(
        self,
        *,
        st: _SymbolCrashState,
        raw_target: DefensiveAction,
        freshness_ok: bool,
        stress_scalar: float,
        is_systemic_context: bool,
    ) -> Tuple[DefensiveAction, int, int, str]:
        cfg = self.config
        cur = st.current_action
        cur_sev = DEFENSIVE_SEVERITY[cur]
        tgt_sev = DEFENSIVE_SEVERITY[raw_target]

        # Immediate escalation for equal/higher severity (safety upgrades never lag)
        if tgt_sev > cur_sev:
            st.current_action = raw_target
            st.ticks_in_state = 1
            st.stabilize_streak = 0
            return raw_target, 1, 0, f"ESCALATE_{cur.value}->{raw_target.value}"

        if tgt_sev == cur_sev:
            st.ticks_in_state += 1
            st.stabilize_streak = 0
            return cur, st.ticks_in_state, 0, ""

        # Downgrade requested (tgt_sev < cur_sev): require freshness, stabilization streak, dwell & hysteresis
        if not freshness_ok or is_systemic_context:
            st.ticks_in_state += 1
            st.stabilize_streak = 0
            return cur, st.ticks_in_state, 0, "RECOVERY_BLOCKED"

        # Hysteresis check: stress scalar must settle well below current state's floor before relaxing
        floor_by_state = {
            DefensiveAction.EMERGENCY_HALT: 0.45,
            DefensiveAction.RISK_REDUCTION_ONLY: 0.40,
            DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES: 0.35,
            DefensiveAction.REDUCE_QUOTE_SIZE: 0.28,
            DefensiveAction.WIDEN_QUOTES: 0.22,
            DefensiveAction.NORMAL: 1.0,
        }
        hyst_ok = stress_scalar <= max(0.05, floor_by_state[cur] - cfg.downgrade_hysteresis)
        dwell_needed = cfg.min_dwell_for(cur)
        confirm_needed = (
            cfg.crash_recovery_confirm_ticks
            if cur in (DefensiveAction.RISK_REDUCTION_ONLY, DefensiveAction.EMERGENCY_HALT)
            else cfg.stabilize_confirm_ticks
        )

        st.ticks_in_state += 1
        if hyst_ok:
            st.stabilize_streak += 1
        else:
            st.stabilize_streak = 0

        if st.ticks_in_state >= dwell_needed and st.stabilize_streak >= confirm_needed:
            # Controlled step-down recovery (crash halts step down one defensive tier instead of jumping straight to NORMAL)
            if cur in (DefensiveAction.EMERGENCY_HALT, DefensiveAction.RISK_REDUCTION_ONLY) and tgt_sev < DEFENSIVE_SEVERITY[DefensiveAction.REDUCE_QUOTE_SIZE]:
                next_action = DefensiveAction.REDUCE_QUOTE_SIZE
            elif cur == DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES and raw_target == DefensiveAction.NORMAL:
                next_action = DefensiveAction.WIDEN_QUOTES
            else:
                next_action = raw_target
            st.current_action = next_action
            st.ticks_in_state = 1
            st.stabilize_streak = 0
            return next_action, 1, 0, f"STEP_DOWN_{cur.value}->{next_action.value}"

        return (
            cur,
            st.ticks_in_state,
            st.stabilize_streak,
            f"HOLD_HYSTERESIS({st.ticks_in_state}/{dwell_needed},stab={st.stabilize_streak}/{confirm_needed})",
        )

    def _build_symbol_decision(
        self,
        *,
        obs: CrashObservationInput,
        prev_action: DefensiveAction,
        raw_target: DefensiveAction,
        new_action: DefensiveAction,
        ticks_in_state: int,
        stab_streak: int,
        freshness_ok: bool,
        tick_ret_bps: float,
        window_move_bps: float,
        signed_cascade_bps: float,
        vol_accel: float,
        gap_s: float,
        persistence_s: float,
        liq_stress_s: float,
        is_temp_jump: bool,
        inv_util: float,
        risk: object,
        dv01_util: float,
        pos_notional: float,
        wrong_way: bool,
        corrob: int,
        reasons: Tuple[str, ...],
    ) -> SymbolProtectionDecision:
        from .models import BondRiskMetrics

        assert isinstance(risk, BondRiskMetrics)
        allow_inc = new_action in (
            DefensiveAction.NORMAL,
            DefensiveAction.WIDEN_QUOTES,
            DefensiveAction.REDUCE_QUOTE_SIZE,
        )
        # Preserve unwind capability unless telemetry itself is stale/invalid
        allow_red = freshness_ok
        spread_mult_map = {
            DefensiveAction.NORMAL: 1.0,
            DefensiveAction.WIDEN_QUOTES: 1.55,
            DefensiveAction.REDUCE_QUOTE_SIZE: 1.90,
            DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES: 2.35,
            DefensiveAction.RISK_REDUCTION_ONLY: 2.80,
            DefensiveAction.EMERGENCY_HALT: 3.50,
        }
        inc_size_map = {
            DefensiveAction.NORMAL: 1.0,
            DefensiveAction.WIDEN_QUOTES: 0.85,
            DefensiveAction.REDUCE_QUOTE_SIZE: 0.45,
            DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES: 0.0,
            DefensiveAction.RISK_REDUCTION_ONLY: 0.0,
            DefensiveAction.EMERGENCY_HALT: 0.0,
        }
        red_size_map = {
            DefensiveAction.NORMAL: 1.0,
            DefensiveAction.WIDEN_QUOTES: 1.0,
            DefensiveAction.REDUCE_QUOTE_SIZE: 1.0,
            DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES: 1.25,
            DefensiveAction.RISK_REDUCTION_ONLY: 1.25 if freshness_ok else 0.0,
            DefensiveAction.EMERGENCY_HALT: 0.75 if freshness_ok else 0.0,
        }

        diag = CrashDiagnostics(
            tick_return_bps=round(tick_ret_bps, 4),
            window_move_bps=round(window_move_bps, 4),
            signed_cascade_bps=round(signed_cascade_bps, 4),
            vol_acceleration=round(vol_accel, 4),
            jump_score=round(gap_s, 4),
            crash_persistence_score=round(persistence_s, 4),
            liquidity_stress_score=round(liq_stress_s, 4),
            freshness_ok=freshness_ok,
            is_temporary_jump=is_temp_jump,
            inv_util_ratio=round(inv_util, 4),
            unit_dv01=risk.unit_dv01,
            position_dv01=risk.position_dv01,
            abs_dv01=risk.abs_dv01,
            dv01_util_ratio=round(dv01_util, 4),
            position_notional=round(pos_notional, 2),
            wrong_way_exposure=wrong_way,
            corroborating_signals=corrob,
        )
        explanation = (
            f"{obs.spec.symbol}: {new_action.value} (move={window_move_bps:.1f}bps, "
            f"inv={obs.inventory}, dv01={risk.position_dv01:+.2f}, allow_inc={allow_inc}, allow_red={allow_red})"
        )
        return SymbolProtectionDecision(
            symbol=obs.spec.symbol,
            seq=obs.seq,
            now_ms=obs.now_ms,
            action=new_action,
            previous_action=prev_action,
            raw_target_action=raw_target,
            allow_risk_increasing=allow_inc,
            allow_risk_reducing=allow_red,
            spread_mult=spread_mult_map[new_action],
            risk_increasing_size_mult=inc_size_map[new_action],
            risk_reducing_size_mult=red_size_map[new_action],
            ticks_in_state=ticks_in_state,
            stabilize_streak=stab_streak,
            diagnostics=diag,
            reason_codes=reasons,
            explanation=explanation,
        )

    def evaluate_portfolio(
        self,
        *,
        seq: int,
        now_ms: int,
        current_drawdown_pct: float = 0.0,
        gateway_halted: bool = False,
    ) -> PortfolioProtectionDecision:
        cfg = self.config
        decisions: Dict[str, SymbolProtectionDecision] = {
            s: st.latest_decision
            for s, st in self._states.items()
            if st.latest_decision is not None
        }
        reasons: list[str] = []

        if not decisions:
            res = PortfolioProtectionDecision(
                seq=seq,
                now_ms=now_ms,
                portfolio_action=DefensiveAction.EMERGENCY_HALT if gateway_halted else DefensiveAction.NORMAL,
                systemic_crash_active=False,
                current_drawdown_pct=current_drawdown_pct,
                gateway_halted=gateway_halted,
                portfolio_gross_notional=0.0,
                notional_util_ratio=0.0,
                portfolio_net_dv01=0.0,
                portfolio_gross_dv01=0.0,
                dv01_util_ratio=0.0,
                dv01_hhi=0.0,
                max_symbol_dv01_share=0.0,
                dominant_dv01_symbol=None,
                crashing_symbols=(),
                stale_symbols=(),
                by_symbol={},
                reason_codes=("NO_ACTIVE_SYMBOLS",),
                explanation="No symbol observations recorded yet.",
            )
            self._last_portfolio_decision = res
            return res

        gross_notional = sum(d.diagnostics.position_notional for d in decisions.values())
        notional_util = gross_notional / max(1e-6, cfg.max_notional_exposure)
        net_dv01 = sum(d.diagnostics.position_dv01 for d in decisions.values())
        gross_dv01 = sum(d.diagnostics.abs_dv01 for d in decisions.values())
        dv01_util = gross_dv01 / max(1e-6, cfg.portfolio_dv01_budget)

        dv01_hhi = 0.0
        max_share = 0.0
        dom_sym: Optional[str] = None
        if gross_dv01 > 1e-6:
            for sym, d in decisions.items():
                sh = d.diagnostics.abs_dv01 / gross_dv01
                dv01_hhi += sh * sh
                if sh > max_share:
                    max_share = sh
                    dom_sym = sym

        crashing = tuple(
            s
            for s, d in sorted(decisions.items())
            if d.action in (DefensiveAction.RISK_REDUCTION_ONLY, DefensiveAction.EMERGENCY_HALT)
            and d.diagnostics.freshness_ok
        )
        stale = tuple(s for s, d in sorted(decisions.items()) if not d.diagnostics.freshness_ok)
        crashing_dv01_share = (
            sum(decisions[s].diagnostics.abs_dv01 for s in crashing) / gross_dv01
            if gross_dv01 > 1e-6 and crashing
            else 0.0
        )

        # Systemic crash ONLY if multiple independent instruments crash (or heavy portfolio DV01 budget share crashes)
        crashing_dv01 = sum(decisions[s].diagnostics.abs_dv01 for s in crashing)
        systemic_crash = (
            len(crashing) >= cfg.systemic_min_symbols
            or (
                len(crashing) >= 1
                and dv01_util >= 0.20
                and crashing_dv01_share >= cfg.systemic_dv01_share
                and crashing_dv01 >= 0.20 * cfg.portfolio_dv01_budget
                and len(decisions) > 1
            )
            or len(stale) >= max(2, (len(decisions) + 1) // 2)
        )

        if gateway_halted or not math.isfinite(current_drawdown_pct) or current_drawdown_pct >= cfg.max_drawdown_pct:
            raw_port_action = DefensiveAction.EMERGENCY_HALT
            reasons.append("KILL_SWITCH_OR_DRAWDOWN_BREACH")
        elif any(decisions[s].action == DefensiveAction.EMERGENCY_HALT for s in crashing) and len(crashing) >= cfg.systemic_min_symbols:
            raw_port_action = DefensiveAction.EMERGENCY_HALT
            reasons.append(f"SYSTEMIC_EXTREME_CRASH ({len(crashing)} bonds)")
        elif systemic_crash:
            raw_port_action = DefensiveAction.RISK_REDUCTION_ONLY
            reasons.append(f"SYSTEMIC_CRASH ({len(crashing)} crashing, {len(stale)} stale)")
        elif notional_util >= 0.90 or dv01_util >= 0.90:
            raw_port_action = DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES
            reasons.append(f"PORTFOLIO_EXPOSURE_CAP (notional={notional_util:.0%}, dv01={dv01_util:.0%})")
        elif dv01_util >= 0.55 and dv01_hhi >= cfg.concentration_hhi_warn and max_share >= cfg.concentration_share_crit:
            raw_port_action = DefensiveAction.REDUCE_QUOTE_SIZE
            reasons.append(f"DV01_CONCENTRATION ({dom_sym}={max_share:.0%}, HHI={dv01_hhi:.2f})")
        elif any(d.action in (DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES, DefensiveAction.REDUCE_QUOTE_SIZE, DefensiveAction.WIDEN_QUOTES) for d in decisions.values()):
            # Single-instrument stress stays localized without turning whole portfolio into crash mode
            raw_port_action = DefensiveAction.WIDEN_QUOTES
            reasons.append("LOCALIZED_INSTRUMENT_CAUTION")
        else:
            raw_port_action = DefensiveAction.NORMAL

        # Portfolio-level recovery hysteresis
        if DEFENSIVE_SEVERITY[raw_port_action] > DEFENSIVE_SEVERITY[self._portfolio_action]:
            self._portfolio_action = raw_port_action
            self._portfolio_ticks_in_state = 1
            self._portfolio_stabilize_streak = 0
        elif DEFENSIVE_SEVERITY[raw_port_action] == DEFENSIVE_SEVERITY[self._portfolio_action]:
            self._portfolio_ticks_in_state += 1
            self._portfolio_stabilize_streak = 0
        else:
            self._portfolio_ticks_in_state += 1
            if not gateway_halted and not systemic_crash:
                self._portfolio_stabilize_streak += 1
            else:
                self._portfolio_stabilize_streak = 0
            dwell = cfg.min_dwell_for(self._portfolio_action)
            conf = cfg.crash_recovery_confirm_ticks if self._portfolio_action in (DefensiveAction.RISK_REDUCTION_ONLY, DefensiveAction.EMERGENCY_HALT) else cfg.stabilize_confirm_ticks
            if self._portfolio_ticks_in_state >= dwell and self._portfolio_stabilize_streak >= conf:
                self._portfolio_action = raw_port_action
                self._portfolio_ticks_in_state = 1
                self._portfolio_stabilize_streak = 0
                reasons.append("PORTFOLIO_RECOVERY_TRANSITION")
            else:
                reasons.append("PORTFOLIO_RECOVERY_HYSTERESIS_HOLD")

        out = PortfolioProtectionDecision(
            seq=seq,
            now_ms=now_ms,
            portfolio_action=self._portfolio_action,
            systemic_crash_active=systemic_crash,
            current_drawdown_pct=round(current_drawdown_pct, 6) if math.isfinite(current_drawdown_pct) else 1.0,
            gateway_halted=gateway_halted,
            portfolio_gross_notional=round(gross_notional, 2),
            notional_util_ratio=round(notional_util, 4),
            portfolio_net_dv01=round(net_dv01, 4),
            portfolio_gross_dv01=round(gross_dv01, 4),
            dv01_util_ratio=round(dv01_util, 4),
            dv01_hhi=round(dv01_hhi, 4),
            max_symbol_dv01_share=round(max_share, 4),
            dominant_dv01_symbol=dom_sym,
            crashing_symbols=crashing,
            stale_symbols=stale,
            by_symbol=decisions,
            reason_codes=tuple(reasons) or ("PORTFOLIO_NORMAL",),
            explanation=(
                f"Portfolio: {self._portfolio_action.value} (systemic={systemic_crash}, "
                f"grossNotional=${gross_notional:.0f}, netDV01={net_dv01:+.2f}, grossDV01={gross_dv01:.2f})"
            ),
        )
        self._last_portfolio_decision = out
        return out

    def evaluate_proposed_order(
        self,
        order: OrderIntent,
        *,
        current_inventory: int,
        spec: InstrumentSpec,
        other_symbols_gross_notional: float = 0.0,
        current_drawdown_pct: float = 0.0,
        gateway_halted: bool = False,
    ) -> OrderProtectionVerdict:
        """
        Determines whether a proposed BUY/SELL order is risk-reducing or risk-increasing,
        enforces active crash/DV01 protection state & hard limits, and safely caps unwinds
        so risk reduction cannot overshoot into new risk.
        """
        cfg = self.config
        st = self._states.get(order.symbol)
        sym_dec = st.latest_decision if st is not None else None
        active_state = sym_dec.action if sym_dec is not None else DefensiveAction.NORMAL
        if self._portfolio_action in (DefensiveAction.RISK_REDUCTION_ONLY, DefensiveAction.EMERGENCY_HALT):
            if DEFENSIVE_SEVERITY[self._portfolio_action] > DEFENSIVE_SEVERITY[active_state]:
                active_state = self._portfolio_action

        if (
            order.quantity <= 0
            or not math.isfinite(order.price)
            or order.price <= 0.0
            or not math.isfinite(other_symbols_gross_notional)
            or not math.isfinite(current_drawdown_pct)
        ):
            return OrderProtectionVerdict(
                symbol=order.symbol,
                side=order.side,
                requested_qty=order.quantity,
                approved_qty=0,
                allowed=False,
                is_risk_reducing=False,
                is_risk_increasing=False,
                post_inventory=current_inventory,
                post_position_dv01=0.0,
                active_defensive_state=DefensiveAction.EMERGENCY_HALT,
                reason_code="INVALID_ORDER_OR_RISK_INPUT",
                explanation=f"{order.symbol}: Rejected invalid or non-finite order inputs.",
            )

        sign = 1 if order.side == Side.BUY else -1
        raw_post = current_inventory + sign * order.quantity
        # Pure risk-reducing move must strictly reduce abs(inventory) toward zero
        reduces_toward_zero = (
            (current_inventory > 0 and order.side == Side.SELL)
            or (current_inventory < 0 and order.side == Side.BUY)
        )
        post_abs = abs(raw_post)
        cur_abs = abs(current_inventory)
        is_risk_reducing = reduces_toward_zero and post_abs < cur_abs
        is_risk_increasing = not is_risk_reducing

        # Fail closed on stale/non-finite market state for this symbol or drawdown kill-switch
        freshness_ok = sym_dec.diagnostics.freshness_ok if sym_dec is not None else True
        if not freshness_ok:
            return OrderProtectionVerdict(
                symbol=order.symbol,
                side=order.side,
                requested_qty=order.quantity,
                approved_qty=0,
                allowed=False,
                is_risk_reducing=is_risk_reducing,
                is_risk_increasing=is_risk_increasing,
                post_inventory=current_inventory,
                post_position_dv01=self._bond_dv01(spec, order.price, current_inventory)[1],
                active_defensive_state=DefensiveAction.EMERGENCY_HALT,
                reason_code="STALE_OR_CORRUPT_TELEMETRY_BLOCK",
                explanation=f"{order.symbol}: Blocked under stale/invalid telemetry fail-closed guard.",
            )

        if gateway_halted or current_drawdown_pct >= cfg.max_drawdown_pct:
            # Drawdown/gateway halt forbids all risk-increasing orders; unwinds only permitted when not gateway-locked
            if is_risk_increasing or gateway_halted:
                return OrderProtectionVerdict(
                    symbol=order.symbol,
                    side=order.side,
                    requested_qty=order.quantity,
                    approved_qty=0,
                    allowed=False,
                    is_risk_reducing=is_risk_reducing,
                    is_risk_increasing=is_risk_increasing,
                    post_inventory=current_inventory,
                    post_position_dv01=self._bond_dv01(spec, order.price, current_inventory)[1],
                    active_defensive_state=DefensiveAction.EMERGENCY_HALT,
                    reason_code="KILL_SWITCH_OR_DRAWDOWN_LOCK",
                    explanation=f"{order.symbol}: Blocked under kill-switch / max drawdown protection.",
                )

        # If risk-increasing, check protective state + hard limits
        if is_risk_increasing:
            if active_state in (
                DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES,
                DefensiveAction.RISK_REDUCTION_ONLY,
                DefensiveAction.EMERGENCY_HALT,
            ):
                return OrderProtectionVerdict(
                    symbol=order.symbol,
                    side=order.side,
                    requested_qty=order.quantity,
                    approved_qty=0,
                    allowed=False,
                    is_risk_reducing=False,
                    is_risk_increasing=True,
                    post_inventory=current_inventory,
                    post_position_dv01=self._bond_dv01(spec, order.price, current_inventory)[1],
                    active_defensive_state=active_state,
                    reason_code=f"RISK_INCREASING_BLOCKED_{active_state.value}",
                    explanation=f"{order.symbol}: Risk-increasing {order.side.value} {order.quantity} blocked in {active_state.value}.",
                )

            if post_abs > spec.max_inventory:
                return OrderProtectionVerdict(
                    symbol=order.symbol,
                    side=order.side,
                    requested_qty=order.quantity,
                    approved_qty=0,
                    allowed=False,
                    is_risk_reducing=False,
                    is_risk_increasing=True,
                    post_inventory=current_inventory,
                    post_position_dv01=self._bond_dv01(spec, order.price, current_inventory)[1],
                    active_defensive_state=active_state,
                    reason_code="MAX_INVENTORY_BREACH",
                    explanation=f"{order.symbol}: Rejected; post_inventory {raw_post} exceeds max_inventory {spec.max_inventory}.",
                )

            post_notional = other_symbols_gross_notional + post_abs * order.price
            if post_notional > cfg.max_notional_exposure + 1e-6:
                return OrderProtectionVerdict(
                    symbol=order.symbol,
                    side=order.side,
                    requested_qty=order.quantity,
                    approved_qty=0,
                    allowed=False,
                    is_risk_reducing=False,
                    is_risk_increasing=True,
                    post_inventory=current_inventory,
                    post_position_dv01=self._bond_dv01(spec, order.price, current_inventory)[1],
                    active_defensive_state=active_state,
                    reason_code="MAX_NOTIONAL_BREACH",
                    explanation=f"{order.symbol}: Rejected; post notional ${post_notional:.0f} > ${cfg.max_notional_exposure:.0f}.",
                )

            return OrderProtectionVerdict(
                symbol=order.symbol,
                side=order.side,
                requested_qty=order.quantity,
                approved_qty=order.quantity,
                allowed=True,
                is_risk_reducing=False,
                is_risk_increasing=True,
                post_inventory=raw_post,
                post_position_dv01=self._bond_dv01(spec, order.price, raw_post)[1],
                active_defensive_state=active_state,
                reason_code="APPROVED_RISK_INCREASING",
                explanation=f"{order.symbol}: Approved risk-increasing order in {active_state.value}.",
            )

        # Pure risk-reducing unwind path: clamp so unwind never flips past 0 when risk-increasing is restricted
        if reduces_toward_zero and active_state in (
            DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES,
            DefensiveAction.RISK_REDUCTION_ONLY,
            DefensiveAction.EMERGENCY_HALT,
        ):
            approved = min(order.quantity, cur_abs)
            clipped_post = current_inventory + sign * approved
            return OrderProtectionVerdict(
                symbol=order.symbol,
                side=order.side,
                requested_qty=order.quantity,
                approved_qty=approved,
                allowed=approved > 0,
                is_risk_reducing=True,
                is_risk_increasing=False,
                post_inventory=clipped_post,
                post_position_dv01=self._bond_dv01(spec, order.price, clipped_post)[1],
                active_defensive_state=active_state,
                reason_code="APPROVED_UNWIND_RISK_REDUCTION",
                explanation=f"{order.symbol}: Preserved risk-reducing unwind {order.side.value} {approved} in {active_state.value}.",
            )

        return OrderProtectionVerdict(
            symbol=order.symbol,
            side=order.side,
            requested_qty=order.quantity,
            approved_qty=order.quantity,
            allowed=True,
            is_risk_reducing=True,
            is_risk_increasing=False,
            post_inventory=raw_post,
            post_position_dv01=self._bond_dv01(spec, order.price, raw_post)[1],
            active_defensive_state=active_state,
            reason_code="APPROVED_RISK_REDUCING",
            explanation=f"{order.symbol}: Approved risk-reducing order in {active_state.value}.",
        )


def build_calibrated_crash_config(cfg: Optional[object] = None) -> CrashProtectionConfig:
    """
    Phase 3G calibrated flash-crash & inventory protection parameters aligned <= aegis.env limits.
    """
    if cfg is None:
        return CrashProtectionConfig(
            persistent_move_bps_low=110.0,
            persistent_move_bps_high=320.0,
        )
    return CrashProtectionConfig(
        persistent_move_bps_low=110.0,
        persistent_move_bps_high=320.0,
        default_max_inventory=int(getattr(cfg, "default_max_inventory", 150)),
        max_notional_exposure=float(getattr(cfg, "max_notional_exposure", 55000.0)),
        max_drawdown_pct=float(getattr(cfg, "max_drawdown_pct", 0.15)),
        max_quote_age_ms=float(getattr(cfg, "max_quote_age_ms", 500.0)),
        max_clock_skew_ms=float(getattr(cfg, "max_clock_skew_ms", 250.0)),
    )
