from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Dict, Literal, Optional, Tuple
from uuid import NAMESPACE_URL, uuid5

from .bond_analytics import compute_bond_risk_metrics, solve_ytm_newton_raphson
from .market_sim import round_to_tick
from .models import InstrumentSpec, QuoteEvent
from .quoter import AvellanedaStoikovQuoter
from .regime_detector import MarketRegime, RegimeDecision


class AdaptiveAction(str, Enum):
    COMPETITIVE = "COMPETITIVE"
    STANDARD = "STANDARD"
    DEFENSIVE = "DEFENSIVE"
    SELECTIVE_WITHDRAW = "SELECTIVE_WITHDRAW"
    RISK_REDUCTION = "RISK_REDUCTION"
    RECOVERY_RAMP = "RECOVERY_RAMP"
    WITHDRAWN = "WITHDRAWN"
    REJECTED = "REJECTED"


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return min(hi, max(lo, val))


def _is_finite_pos(val: float) -> bool:
    return math.isfinite(val) and val > 0.0


@dataclass(frozen=True)
class AdaptiveQuoterConfig:
    """
    Isolated configuration for AdaptiveQuoter.
    Does not mutate AvellanedaStoikovQuoter parameters (gamma, kappa, horizon_years)
    or gateway risk limits loaded from aegis.env / instruments.json.
    """

    # Spread regime multipliers
    calm_spread_mult: float = 0.88
    normal_spread_mult: float = 1.00
    predator_spread_mult: float = 1.50
    liquidity_stress_spread_mult: float = 1.75
    high_vol_spread_mult: float = 1.95
    toxic_spread_mult: float = 2.20
    jump_spread_mult: float = 2.80
    flash_crash_spread_mult: float = 3.20
    extreme_crash_spread_mult: float = 4.00
    unknown_regime_spread_mult: float = 1.20
    min_spread_mult: float = 0.75
    max_spread_mult: float = 5.00
    min_fee_edge_bps: float = 1.5

    # Quote sizing regime multipliers
    calm_size_mult: float = 1.15
    normal_size_mult: float = 1.00
    predator_size_mult: float = 0.50
    liquidity_stress_size_mult: float = 0.45
    high_vol_size_mult: float = 0.45
    toxic_size_mult: float = 0.35
    unknown_regime_size_mult: float = 0.80

    # Latency awareness (soft defense below hard TTL limit)
    latency_warn_ms: float = 120.0
    max_quote_age_ms: float = 500.0
    max_clock_skew_ms: float = 250.0
    max_latency_spread_add: float = 0.65
    min_latency_size_mult: float = 0.40

    # Toxicity & markout scaling
    toxic_rate_warn: float = 0.25
    toxic_rate_crit: float = 0.45
    toxic_min_samples: int = 8
    markout_warn_bps: float = -1.0
    markout_crit_bps: float = -4.5
    missing_telemetry_spread_floor: float = 1.15
    missing_telemetry_size_cap: float = 0.80

    # Liquidity adaptation
    min_depth_size_mult: float = 0.25

    # DV01 & inventory skew (expressed in fixed-income risk units)
    symbol_dv01_budget: float = 5.0
    portfolio_dv01_budget: float = 25.0
    dv01_skew_ticks_per_unit: float = 1.4
    portfolio_dv01_skew_ticks_per_unit: float = 0.8
    imbalance_skew_ticks: float = 1.5
    inv_soft_ratio: float = 0.50
    inv_throttle_ratio: float = 0.85

    # Hard risk limits (must match or stay <= aegis.env limits; never raised)
    max_notional_exposure: float = 55000.0
    max_drawdown_pct: float = 0.15

    # Crisis behavior & controlled recovery hysteresis
    withdraw_on_price_jump: bool = True
    withdraw_on_extreme_crash: bool = True
    recovery_hold_ticks: int = 2
    recovery_ramp_ticks: int = 6
    recovery_spread_surcharge: float = 0.80
    recovery_min_size_mult: float = 0.25


@dataclass(frozen=True)
class AdaptiveQuoteContext:
    """Explicit observable market, toxicity, latency, DV01, and risk inputs."""

    spec: InstrumentSpec
    seq: int
    now_ms: int
    true_fair_value: float
    perceived_fair_value: float
    vol_annual: float
    perceived_source_ts_ms: int
    inventory: int
    other_symbols_gross_notional: float = 0.0
    portfolio_net_dv01: float = 0.0
    portfolio_gross_dv01: float = 0.0
    current_drawdown_pct: float = 0.0
    halted: bool = False
    freeze_quotes: bool = False
    imbalance: float = 0.0
    spread_bps: Optional[float] = None
    baseline_spread_bps: float = 6.0
    book_depth: Optional[float] = None
    baseline_book_depth: float = 100.0
    toxic_fill_rate: Optional[float] = None
    settled_toxic_samples: int = 0
    overdue_unsettled_count: int = 0
    toxicity_stale: bool = False
    markout_100_bps: Optional[float] = None
    markout_500_bps: Optional[float] = None
    markout_1000_bps: Optional[float] = None
    regime_decision: Optional[RegimeDecision] = None


@dataclass(frozen=True)
class AdaptiveQuoteResult:
    symbol: str
    seq: int
    now_ms: int
    action: AdaptiveAction
    effective_regime: MarketRegime
    regime_known: bool
    quote: Optional[QuoteEvent]
    rejected: bool
    rejection_reason: Optional[str]
    risk_reduction_only: bool
    in_recovery: bool
    recovery_progress: float
    spread_mult: float
    bid_size_mult: float
    ask_size_mult: float
    inventory_dv01_skew_dollars: float
    portfolio_dv01_util: float
    symbol_dv01_util: float
    reason_codes: Tuple[str, ...]
    explanation: str


@dataclass
class _SymbolRecoveryState:
    cooldown_rem: int = 0
    recovery_progress: float = 1.0
    last_crisis_regime: Optional[MarketRegime] = None


class AdaptiveQuoter:
    """
    Isolated adaptive quoting layer wrapping an unmodified AvellanedaStoikovQuoter.

    Preserves base AS parameters (gamma, kappa, horizon_years) and enforces strict
    safety, DV01-aware skew, missing-telemetry caution, stale-data rejection,
    risk-limit clamping, and controlled post-crisis recovery.
    """

    def __init__(
        self,
        *,
        base_quoter: Optional[AvellanedaStoikovQuoter] = None,
        config: Optional[AdaptiveQuoterConfig] = None,
        include_bond_analytics: bool = True,
    ) -> None:
        self._base_quoter = base_quoter or AvellanedaStoikovQuoter()
        self.config = config or AdaptiveQuoterConfig()
        self._include_bond_analytics = include_bond_analytics
        self._recovery: Dict[str, _SymbolRecoveryState] = {}

    def reset_recovery(self, symbol: Optional[str] = None) -> None:
        if symbol is None:
            self._recovery.clear()
        else:
            self._recovery.pop(symbol, None)

    def get_recovery_state(self, symbol: str) -> Tuple[int, float]:
        st = self._recovery.get(symbol)
        if st is None:
            return 0, 1.0
        return st.cooldown_rem, st.recovery_progress

    def adapt_quote(
        self,
        ctx: AdaptiveQuoteContext,
        *,
        base_quote: Optional[QuoteEvent] = None,
    ) -> AdaptiveQuoteResult:
        cfg = self.config
        spec = ctx.spec
        rec = self._recovery.setdefault(spec.symbol, _SymbolRecoveryState())
        reasons: list[str] = []

        # 1. Fail-closed validation of numeric inputs and execution safety state
        core_floats = (
            ctx.true_fair_value,
            ctx.perceived_fair_value,
            ctx.vol_annual,
            ctx.imbalance,
            ctx.other_symbols_gross_notional,
            ctx.portfolio_net_dv01,
            ctx.portfolio_gross_dv01,
            ctx.current_drawdown_pct,
        )
        if not all(math.isfinite(x) for x in core_floats) or not (
            _is_finite_pos(ctx.true_fair_value)
            and _is_finite_pos(ctx.perceived_fair_value)
            and ctx.vol_annual >= 0.0
            and _is_finite_pos(spec.tick_size)
            and spec.lot_size > 0
            and spec.max_inventory > 0
        ):
            return self._reject(
                ctx=ctx,
                rec=rec,
                regime=self._resolve_regime(ctx)[0],
                regime_known=ctx.regime_decision is not None,
                reason_code="NON_FINITE_OR_INVALID_INPUT",
                explanation=f"{spec.symbol}: REJECTED non-finite or invalid market/risk inputs.",
            )

        optional_nums = (
            ctx.spread_bps,
            ctx.book_depth,
            ctx.toxic_fill_rate,
            ctx.markout_100_bps,
            ctx.markout_500_bps,
            ctx.markout_1000_bps,
        )
        for opt in optional_nums:
            if opt is not None and not math.isfinite(opt):
                return self._reject(
                    ctx=ctx,
                    rec=rec,
                    regime=self._resolve_regime(ctx)[0],
                    regime_known=ctx.regime_decision is not None,
                    reason_code="NON_FINITE_TELEMETRY",
                    explanation=f"{spec.symbol}: REJECTED non-finite optional telemetry.",
                )

        if base_quote is not None:
            bq_nums = (
                base_quote.bid_price,
                base_quote.ask_price,
                base_quote.reservation_price,
                base_quote.fair_value,
                base_quote.perceived_fair_value,
                base_quote.spread_bps,
            )
            if not all(math.isfinite(x) for x in bq_nums) or base_quote.bid_price <= 0.0 or base_quote.ask_price <= 0.0:
                return self._reject(
                    ctx=ctx,
                    rec=rec,
                    regime=self._resolve_regime(ctx)[0],
                    regime_known=ctx.regime_decision is not None,
                    reason_code="NON_FINITE_BASE_QUOTE",
                    explanation=f"{spec.symbol}: REJECTED non-finite base quote.",
                )

        eff_regime, regime_known = self._resolve_regime(ctx)

        if ctx.halted or ctx.current_drawdown_pct >= cfg.max_drawdown_pct:
            return self._reject(
                ctx=ctx,
                rec=rec,
                regime=eff_regime,
                regime_known=regime_known,
                reason_code="DRAWDOWN_OR_HALT_LOCK",
                explanation=f"{spec.symbol}: REJECTED under halt/drawdown protection (dd={ctx.current_drawdown_pct:.2%}).",
            )

        # 2. Latency & clock skew fail-closed checks
        skew_ms = float(ctx.perceived_source_ts_ms - ctx.now_ms)
        if skew_ms > cfg.max_clock_skew_ms:
            return self._reject(
                ctx=ctx,
                rec=rec,
                regime=MarketRegime.DATA_STALE,
                regime_known=regime_known,
                reason_code="CLOCK_SKEW_EXCEEDED",
                explanation=f"{spec.symbol}: REJECTED clock skew {skew_ms:.0f}ms > {cfg.max_clock_skew_ms:.0f}ms.",
            )

        quote_age_ms = float(max(0, ctx.now_ms - ctx.perceived_source_ts_ms))
        if eff_regime == MarketRegime.DATA_STALE or quote_age_ms > cfg.max_quote_age_ms:
            rec.cooldown_rem = cfg.recovery_hold_ticks
            rec.recovery_progress = 0.0
            rec.last_crisis_regime = MarketRegime.DATA_STALE
            return self._reject(
                ctx=ctx,
                rec=rec,
                regime=MarketRegime.DATA_STALE,
                regime_known=regime_known,
                reason_code="DATA_STALE_QUOTE_REJECTED",
                explanation=f"{spec.symbol}: REJECTED stale market data (age={quote_age_ms:.0f}ms, regime={eff_regime.value}).",
            )

        if ctx.freeze_quotes:
            return self._reject(
                ctx=ctx,
                rec=rec,
                regime=eff_regime,
                regime_known=regime_known,
                reason_code="FEED_FROZEN_REJECTED",
                explanation=f"{spec.symbol}: REJECTED because market feed freeze flag is active.",
            )

        # 3. Compute or wrap untouched base AS quote without mutating caller's base_quote
        ref_quote = (
            base_quote
            if base_quote is not None
            else self._base_quoter.compute_quote(
                spec=spec,
                seq=ctx.seq,
                true_fair_value=ctx.true_fair_value,
                perceived_fair_value=ctx.perceived_fair_value,
                vol_annual=ctx.vol_annual,
                inventory=ctx.inventory,
                perceived_source_ts_ms=ctx.perceived_source_ts_ms,
                now_ms=ctx.now_ms,
                adaptive_spread_mult=1.0,
                halted=False,
                freeze_quotes=False,
                imbalance=ctx.imbalance,
                include_bond_analytics=self._include_bond_analytics,
            )
        )

        # Fixed-income bond & portfolio DV01 metrics
        if self._include_bond_analytics:
            bond_risk = compute_bond_risk_metrics(spec, ctx.true_fair_value, ctx.inventory)
            unit_dv01 = bond_risk.unit_dv01
            pos_dv01 = bond_risk.position_dv01
            fair_ytm_pct = bond_risk.ytm_pct
        else:
            unit_dv01 = max(1e-4, spec.maturity_years * 0.009)
            pos_dv01 = ctx.inventory * unit_dv01
            fair_ytm_pct = 0.0

        sym_dv01_util = _clamp(abs(pos_dv01) / max(1e-6, cfg.symbol_dv01_budget), 0.0, 2.0)
        port_dv01_util = _clamp(abs(ctx.portfolio_gross_dv01) / max(1e-6, cfg.portfolio_dv01_budget), 0.0, 2.0)
        inv_ratio = abs(ctx.inventory) / max(1, spec.max_inventory)

        # 4. Update recovery hysteresis state machine
        crisis_regimes = (
            MarketRegime.EXTREME_CRASH,
            MarketRegime.FLASH_CRASH,
            MarketRegime.PRICE_JUMP,
        )
        in_recovery = False
        if eff_regime in crisis_regimes:
            rec.cooldown_rem = cfg.recovery_hold_ticks
            rec.recovery_progress = 0.0
            rec.last_crisis_regime = eff_regime
            reasons.append(f"CRISIS_{eff_regime.value}")
        elif eff_regime in (MarketRegime.HIGH_VOLATILITY, MarketRegime.TOXIC_FLOW, MarketRegime.LIQUIDITY_STRESS):
            # Active non-crash stress is DEFENSIVE; if already recovering from prior crisis, cap recovery ramp
            if rec.last_crisis_regime is not None or rec.cooldown_rem > 0 or rec.recovery_progress < 0.999:
                rec.recovery_progress = min(rec.recovery_progress, 0.50)
                reasons.append("STRESS_RECOVERY_CAP")
            else:
                rec.recovery_progress = min(rec.recovery_progress, 0.65)
                rec.last_crisis_regime = eff_regime
                reasons.append(f"STRESS_{eff_regime.value}")
        elif eff_regime in (MarketRegime.CALM, MarketRegime.NORMAL):
            if rec.cooldown_rem > 0:
                rec.cooldown_rem -= 1
                in_recovery = True
                reasons.append(f"RECOVERY_HOLD_{rec.cooldown_rem}T")
            elif rec.recovery_progress < 1.0:
                step = 1.0 / max(1, cfg.recovery_ramp_ticks)
                rec.recovery_progress = min(1.0, rec.recovery_progress + step)
                if rec.recovery_progress < 1.0:
                    in_recovery = True
                    reasons.append(f"RECOVERY_RAMP_{rec.recovery_progress:.2f}")
                else:
                    rec.last_crisis_regime = None
        else:
            # PREDATOR_FLOW or unknown: pause upward recovery progression
            if rec.recovery_progress < 1.0 or rec.cooldown_rem > 0:
                in_recovery = True

        # 5. Handle emergency withdrawal / pure risk-reduction regimes
        if eff_regime == MarketRegime.EXTREME_CRASH and cfg.withdraw_on_extreme_crash and ctx.inventory == 0:
            reasons.append("EXTREME_CRASH_FLAT_WITHDRAW")
            return self._withdrawn(
                ctx=ctx,
                rec=rec,
                regime=eff_regime,
                regime_known=regime_known,
                sym_dv01_util=sym_dv01_util,
                port_dv01_util=port_dv01_util,
                reasons=tuple(reasons),
                explanation=f"{spec.symbol}: WITHDRAWN flat during EXTREME_CRASH emergency.",
            )

        if eff_regime == MarketRegime.PRICE_JUMP and cfg.withdraw_on_price_jump and ctx.inventory == 0:
            reasons.append("PRICE_JUMP_FLAT_WITHDRAW")
            return self._withdrawn(
                ctx=ctx,
                rec=rec,
                regime=eff_regime,
                regime_known=regime_known,
                sym_dv01_util=sym_dv01_util,
                port_dv01_util=port_dv01_util,
                reasons=tuple(reasons),
                explanation=f"{spec.symbol}: WITHDRAWN flat during PRICE_JUMP shock.",
            )

        # 6. Compute adaptive spread multiplier
        regime_spread_map = {
            MarketRegime.CALM: cfg.calm_spread_mult,
            MarketRegime.NORMAL: cfg.normal_spread_mult,
            MarketRegime.PREDATOR_FLOW: cfg.predator_spread_mult,
            MarketRegime.LIQUIDITY_STRESS: cfg.liquidity_stress_spread_mult,
            MarketRegime.HIGH_VOLATILITY: cfg.high_vol_spread_mult,
            MarketRegime.TOXIC_FLOW: cfg.toxic_spread_mult,
            MarketRegime.PRICE_JUMP: cfg.jump_spread_mult,
            MarketRegime.FLASH_CRASH: cfg.flash_crash_spread_mult,
            MarketRegime.EXTREME_CRASH: cfg.extreme_crash_spread_mult,
            MarketRegime.DATA_STALE: cfg.extreme_crash_spread_mult,
        }
        spread_mult = regime_spread_map[eff_regime] if regime_known else max(regime_spread_map[eff_regime], cfg.unknown_regime_spread_mult)
        if not regime_known:
            reasons.append("UNKNOWN_REGIME_CAUTION")

        # Soft volatility & vol-acceleration scaling from decision features if available
        if ctx.regime_decision is not None:
            feat = ctx.regime_decision.features
            if feat.effective_vol_ratio > 1.25:
                spread_mult += min(1.0, 0.22 * (feat.effective_vol_ratio - 1.25))
            if feat.vol_acceleration > 1.15:
                spread_mult += min(0.5, 0.30 * (feat.vol_acceleration - 1.15))

        # Latency softening inside safe TTL window
        if quote_age_ms > cfg.latency_warn_ms:
            lat_frac = _clamp(
                (quote_age_ms - cfg.latency_warn_ms) / max(1.0, cfg.max_quote_age_ms - cfg.latency_warn_ms),
                0.0,
                1.0,
            )
            spread_mult += cfg.max_latency_spread_add * lat_frac
            latency_size_mult = max(cfg.min_latency_size_mult, 1.0 - (1.0 - cfg.min_latency_size_mult) * lat_frac)
            reasons.append(f"LATENCY_DEFENSE_{quote_age_ms:.0f}MS")
        else:
            latency_size_mult = 1.0

        # Toxicity & markout telemetry inspection (missing telemetry NEVER lowers risk or widens discount)
        tox_missing = (
            ctx.toxic_fill_rate is None
            or ctx.settled_toxic_samples < cfg.toxic_min_samples
            or ctx.toxicity_stale
            or ctx.overdue_unsettled_count > 0
        )
        tox_severity = 0.0
        if ctx.toxic_fill_rate is not None and ctx.settled_toxic_samples >= cfg.toxic_min_samples:
            tox_severity = max(
                tox_severity,
                _clamp((ctx.toxic_fill_rate - cfg.toxic_rate_warn) / max(1e-6, cfg.toxic_rate_crit - cfg.toxic_rate_warn), 0.0, 1.5),
            )
        markouts = [m for m in (ctx.markout_100_bps, ctx.markout_500_bps, ctx.markout_1000_bps) if m is not None]
        worst_mo = min(markouts) if markouts else None
        if worst_mo is not None and worst_mo < cfg.markout_warn_bps:
            mo_sev = _clamp((cfg.markout_warn_bps - worst_mo) / max(1e-6, cfg.markout_warn_bps - cfg.markout_crit_bps), 0.0, 1.5)
            tox_severity = max(tox_severity, mo_sev)

        if tox_severity > 0.0:
            spread_mult += 0.65 * tox_severity
            reasons.append("TOXICITY_WIDEN")

        # Liquidity telemetry inspection
        liq_missing = ctx.spread_bps is None or ctx.book_depth is None
        depth_ratio = (
            _clamp(ctx.book_depth / max(1.0, ctx.baseline_book_depth), 0.05, 2.0)
            if ctx.book_depth is not None
            else 1.0
        )
        mkt_spread_ratio = (
            _clamp(ctx.spread_bps / max(0.5, ctx.baseline_spread_bps), 0.5, 4.0)
            if ctx.spread_bps is not None
            else 1.0
        )
        if mkt_spread_ratio > 1.35:
            spread_mult += 0.35 * (mkt_spread_ratio - 1.35)
        if depth_ratio < 0.70:
            spread_mult += 0.50 * (0.70 - depth_ratio)
            reasons.append("THIN_BOOK_WIDEN")

        if tox_missing or liq_missing or not regime_known:
            spread_mult = max(spread_mult, cfg.missing_telemetry_spread_floor)
            if tox_missing:
                reasons.append("TOX_TELEMETRY_MISSING_CAUTION")
            if liq_missing:
                reasons.append("LIQ_TELEMETRY_MISSING_CAUTION")
            if ctx.overdue_unsettled_count > 0:
                spread_mult += min(0.6, 0.15 * ctx.overdue_unsettled_count)

        # Post-crisis recovery spread surcharge decays smoothly as recovery_progress -> 1.0
        if in_recovery:
            spread_mult += cfg.recovery_spread_surcharge * (1.0 - rec.recovery_progress)

        spread_mult = _clamp(spread_mult, cfg.min_spread_mult, cfg.max_spread_mult)

        # 7. DV01-aware & Inventory-aware Reservation Price Skew
        # Combines base AS reservation price with explicit bond-DV01, portfolio-duration, and flow-imbalance skew
        dv01_skew = -(pos_dv01 * cfg.dv01_skew_ticks_per_unit * spec.tick_size)
        net_port_pressure = _clamp(ctx.portfolio_net_dv01 / max(1e-6, cfg.portfolio_dv01_budget), -2.0, 2.0)
        # Scale portfolio rate skew by this bond's sensitivity (unit_dv01 / ref_dv01)
        port_dv01_skew = -(net_port_pressure * (unit_dv01 / 0.04) * cfg.portfolio_dv01_skew_ticks_per_unit * spec.tick_size)
        flow_skew = _clamp(ctx.imbalance, -1.0, 1.0) * cfg.imbalance_skew_ticks * spec.tick_size
        # During adverse flow, push reservation slightly away from directional predator sweeps
        if worst_mo is not None and worst_mo < -1.0 and abs(ctx.imbalance) > 0.25:
            flow_skew *= 1.5

        total_extra_skew = dv01_skew + port_dv01_skew + flow_skew
        reservation = ref_quote.reservation_price + total_extra_skew

        base_half = max(spec.tick_size, 0.5 * (ref_quote.ask_price - ref_quote.bid_price))
        fee_half_floor = ctx.perceived_fair_value * (cfg.min_fee_edge_bps * 0.5 * 1e-4)
        min_safe_half = max(spec.tick_size, fee_half_floor)
        half_spread = max(min_safe_half, base_half * spread_mult)

        bid_price = round_to_tick(reservation - half_spread, spec.tick_size)
        ask_price = round_to_tick(reservation + half_spread, spec.tick_size)
        if ask_price <= bid_price:
            ask_price = round_to_tick(bid_price + spec.tick_size, spec.tick_size)

        # 8. Dynamic Bid and Ask Sizing (regime, liquidity, toxicity, DV01, inventory, recovery)
        regime_size_map = {
            MarketRegime.CALM: cfg.calm_size_mult,
            MarketRegime.NORMAL: cfg.normal_size_mult,
            MarketRegime.PREDATOR_FLOW: cfg.predator_size_mult,
            MarketRegime.LIQUIDITY_STRESS: cfg.liquidity_stress_size_mult,
            MarketRegime.HIGH_VOLATILITY: cfg.high_vol_size_mult,
            MarketRegime.TOXIC_FLOW: cfg.toxic_size_mult,
            MarketRegime.PRICE_JUMP: 0.30,
            MarketRegime.FLASH_CRASH: 0.35,
            MarketRegime.EXTREME_CRASH: 0.25,
            MarketRegime.DATA_STALE: 0.0,
        }
        base_size_mult = regime_size_map[eff_regime] if regime_known else min(regime_size_map[eff_regime], cfg.unknown_regime_size_mult)
        if tox_missing or liq_missing or not regime_known:
            base_size_mult = min(base_size_mult, cfg.missing_telemetry_size_cap)

        liq_size_mult = _clamp(depth_ratio, cfg.min_depth_size_mult, 1.0)
        tox_size_mult = _clamp(1.0 - 0.55 * tox_severity, 0.20, 1.0)
        dv01_risk_mult = _clamp(1.0 - 0.35 * max(sym_dv01_util, port_dv01_util), 0.25, 1.0)
        if in_recovery:
            rec_floor = cfg.recovery_min_size_mult if rec.cooldown_rem > 0 else (
                cfg.recovery_min_size_mult + (1.0 - cfg.recovery_min_size_mult) * rec.recovery_progress
            )
            base_size_mult = min(base_size_mult, rec_floor)

        common_mult = base_size_mult * liq_size_mult * tox_size_mult * latency_size_mult

        bid_mult = common_mult
        ask_mult = common_mult

        # Asymmetric inventory + DV01 pressure: curtail risk-increasing side, keep unwind side active
        if ctx.inventory > 0:
            bid_mult *= dv01_risk_mult * _clamp(1.0 - 0.65 * inv_ratio, 0.15, 1.0)
            ask_mult = max(ask_mult, min(1.5, common_mult + 0.5 * inv_ratio))
        elif ctx.inventory < 0:
            ask_mult *= dv01_risk_mult * _clamp(1.0 - 0.65 * inv_ratio, 0.15, 1.0)
            bid_mult = max(bid_mult, min(1.5, common_mult + 0.5 * inv_ratio))
        elif port_dv01_util > 0.5:
            # Even when flat in this symbol, respect net portfolio duration direction
            if ctx.portfolio_net_dv01 > 0:
                bid_mult *= dv01_risk_mult
            elif ctx.portfolio_net_dv01 < 0:
                ask_mult *= dv01_risk_mult

        # Asymmetric flow imbalance defense in PREDATOR_FLOW / TOXIC_FLOW
        if eff_regime in (MarketRegime.PREDATOR_FLOW, MarketRegime.TOXIC_FLOW):
            severe_toxic_side = eff_regime == MarketRegime.TOXIC_FLOW and worst_mo is not None and worst_mo <= -2.0
            if ctx.imbalance >= 0.45:
                # Heavy bid imbalance predicts upward sweep -> ask is vulnerable
                if severe_toxic_side and ctx.imbalance >= 0.55 and ctx.inventory <= 0:
                    ask_mult = 0.0
                    reasons.append("ASK_WITHDRAWN_TOXIC_IMBALANCE")
                else:
                    ask_mult *= 0.35
                    reasons.append("ASK_THROTTLED_PREDATOR_IMBALANCE")
            elif ctx.imbalance <= -0.45:
                # Heavy ask imbalance predicts downward sweep -> bid is vulnerable
                if severe_toxic_side and ctx.imbalance <= -0.55 and ctx.inventory >= 0:
                    bid_mult = 0.0
                    reasons.append("BID_WITHDRAWN_TOXIC_IMBALANCE")
                else:
                    bid_mult *= 0.35
                    reasons.append("BID_THROTTLED_PREDATOR_IMBALANCE")

        # Pure risk-reduction mode during FLASH_CRASH / EXTREME_CRASH / PRICE_JUMP (when inventory != 0)
        risk_reduction_only = False
        if eff_regime in (MarketRegime.FLASH_CRASH, MarketRegime.EXTREME_CRASH, MarketRegime.PRICE_JUMP) or (
            in_recovery and rec.cooldown_rem > 0
        ):
            risk_reduction_only = True
            if ctx.inventory > 0:
                bid_mult = 0.0
                ask_mult = max(ask_mult, 0.75)
                reasons.append("RISK_REDUCE_SELL_ONLY")
            elif ctx.inventory < 0:
                ask_mult = 0.0
                bid_mult = max(bid_mult, 0.75)
                reasons.append("RISK_REDUCE_BUY_ONLY")
            else:
                bid_mult = 0.0
                ask_mult = 0.0
                reasons.append("WITHDRAW_BOTH_SIDES_FLAT")

        # Translate multipliers into integer sizes (keeping zero only when intentionally 0)
        raw_bid_size = 0 if bid_mult <= 0.0 else max(1, int(round(spec.lot_size * bid_mult)))
        raw_ask_size = 0 if ask_mult <= 0.0 else max(1, int(round(spec.lot_size * ask_mult)))

        # Hard inventory & throttle limits matching AvellanedaStoikovQuoter / Gateway
        if ctx.inventory >= int(spec.max_inventory * cfg.inv_throttle_ratio):
            raw_bid_size = 0
            reasons.append("INV_LONG_THROTTLE")
        if ctx.inventory <= -int(spec.max_inventory * cfg.inv_throttle_ratio):
            raw_ask_size = 0
            reasons.append("INV_SHORT_THROTTLE")

        max_buy_inv = max(0, spec.max_inventory - ctx.inventory)
        max_sell_inv = max(0, spec.max_inventory + ctx.inventory)
        bid_size = min(raw_bid_size, max_buy_inv)
        ask_size = min(raw_ask_size, max_sell_inv)

        # Hard portfolio notional headroom enforcement (zero breach guarantee; risk-reducing unwinds permitted)
        notional_headroom = max(0.0, cfg.max_notional_exposure - max(0.0, ctx.other_symbols_gross_notional))
        max_inv_for_buy = int(math.floor(notional_headroom / max(1e-6, bid_price)))
        max_inv_for_sell = int(math.floor(notional_headroom / max(1e-6, ask_price)))
        # Risk-reducing fills shrink exposure first; cap new risk at max_notional_exposure
        buy_notional_cap = max(max(0, -ctx.inventory), max_inv_for_buy - ctx.inventory)
        sell_notional_cap = max(max(0, ctx.inventory), max_inv_for_sell + ctx.inventory)
        if bid_size > buy_notional_cap:
            bid_size = buy_notional_cap
            reasons.append("NOTIONAL_CAP_BID")
        if ask_size > sell_notional_cap:
            ask_size = sell_notional_cap
            reasons.append("NOTIONAL_CAP_ASK")

        # Determine final status & action
        if bid_size == 0 and ask_size == 0:
            return self._withdrawn(
                ctx=ctx,
                rec=rec,
                regime=eff_regime,
                regime_known=regime_known,
                sym_dv01_util=sym_dv01_util,
                port_dv01_util=port_dv01_util,
                reasons=tuple(reasons) or ("BOTH_SIDES_ZERO",),
                explanation=f"{spec.symbol}: All quotes withdrawn ({eff_regime.value}).",
            )

        status: Literal["ACTIVE", "THROTTLED", "HALTED", "FROZEN"]
        if bid_size == 0 or ask_size == 0 or risk_reduction_only:
            status = "THROTTLED"
        else:
            status = "ACTIVE"

        if in_recovery:
            action = AdaptiveAction.RECOVERY_RAMP
        elif risk_reduction_only:
            action = AdaptiveAction.RISK_REDUCTION
        elif bid_size == 0 or ask_size == 0:
            action = AdaptiveAction.SELECTIVE_WITHDRAW
        elif eff_regime == MarketRegime.CALM and not tox_missing and not liq_missing:
            action = AdaptiveAction.COMPETITIVE
        elif eff_regime == MarketRegime.NORMAL and not reasons:
            action = AdaptiveAction.STANDARD
        else:
            action = AdaptiveAction.DEFENSIVE

        # Recompute final quote analytics cleanly
        mid = 0.5 * (bid_price + ask_price)
        spread_bps = round(((ask_price - bid_price) / max(1e-6, mid)) * 10000.0, 4)
        if self._include_bond_analytics:
            bid_ytm = round(
                solve_ytm_newton_raphson(
                    bid_price,
                    spec.coupon_bps,
                    spec.maturity_years,
                    par_value=spec.par_value,
                    frequency=spec.frequency,
                )
                * 100.0,
                4,
            )
            ask_ytm = round(
                solve_ytm_newton_raphson(
                    ask_price,
                    spec.coupon_bps,
                    spec.maturity_years,
                    par_value=spec.par_value,
                    frequency=spec.frequency,
                )
                * 100.0,
                4,
            )
        else:
            bid_ytm = 0.0
            ask_ytm = 0.0

        det_qid = str(
            uuid5(
                NAMESPACE_URL,
                f"aegismm-adapt:{ctx.seq}:{spec.symbol}:{bid_price:.6f}:{ask_price:.6f}:{bid_size}:{ask_size}:{ctx.now_ms}",
            )
        )
        final_quote = QuoteEvent(
            quote_id=det_qid,
            seq=ctx.seq,
            symbol=spec.symbol,
            bid_price=bid_price,
            ask_price=ask_price,
            bid_size=bid_size,
            ask_size=ask_size,
            bid_ytm_pct=bid_ytm,
            ask_ytm_pct=ask_ytm,
            fair_ytm_pct=fair_ytm_pct,
            unit_dv01=unit_dv01,
            position_dv01=pos_dv01,
            reservation_price=round(reservation, 6),
            fair_value=round(ctx.true_fair_value, 6),
            perceived_fair_value=round(ctx.perceived_fair_value, 6),
            spread_bps=spread_bps,
            inventory=ctx.inventory,
            volatility_annual=round(ctx.vol_annual, 6),
            quote_age_ms=round(quote_age_ms, 3),
            quote_issued_ts_ms=int(ctx.perceived_source_ts_ms),
            status=status,
            ts_ms=ctx.now_ms,
        )

        # Final fail-closed invariant gate on output QuoteEvent
        if not self._validate_output_quote(ctx=ctx, quote=final_quote, max_notional_exposure=cfg.max_notional_exposure):
            return self._reject(
                ctx=ctx,
                rec=rec,
                regime=eff_regime,
                regime_known=regime_known,
                reason_code="OUTPUT_INVARIANT_FAILED",
                explanation=f"{spec.symbol}: REJECTED output failed final safety invariant gate.",
            )

        explanation = (
            f"{spec.symbol}: {eff_regime.value} -> {action.value} "
            f"(spread_x={spread_mult:.2f}, bid={bid_size}, ask={ask_size}, "
            f"dv01_skew={total_extra_skew:+.4f}, rec={rec.recovery_progress:.2f})"
        )
        return AdaptiveQuoteResult(
            symbol=spec.symbol,
            seq=ctx.seq,
            now_ms=ctx.now_ms,
            action=action,
            effective_regime=eff_regime,
            regime_known=regime_known,
            quote=final_quote,
            rejected=False,
            rejection_reason=None,
            risk_reduction_only=risk_reduction_only,
            in_recovery=in_recovery,
            recovery_progress=round(rec.recovery_progress, 4),
            spread_mult=round(spread_mult, 4),
            bid_size_mult=round(bid_mult, 4),
            ask_size_mult=round(ask_mult, 4),
            inventory_dv01_skew_dollars=round(total_extra_skew, 6),
            portfolio_dv01_util=round(port_dv01_util, 4),
            symbol_dv01_util=round(sym_dv01_util, 4),
            reason_codes=tuple(reasons) if reasons else (f"REGIME_{eff_regime.value}",),
            explanation=explanation,
        )

    def _resolve_regime(self, ctx: AdaptiveQuoteContext) -> Tuple[MarketRegime, bool]:
        if ctx.regime_decision is None:
            # Rule: Never treat unknown regime as CALM
            return MarketRegime.NORMAL, False
        return ctx.regime_decision.regime, True

    def _validate_output_quote(
        self,
        *,
        ctx: AdaptiveQuoteContext,
        quote: QuoteEvent,
        max_notional_exposure: float,
    ) -> bool:
        nums = (
            quote.bid_price,
            quote.ask_price,
            quote.bid_ytm_pct,
            quote.ask_ytm_pct,
            quote.fair_ytm_pct,
            quote.unit_dv01,
            quote.position_dv01,
            quote.reservation_price,
            quote.spread_bps,
            quote.quote_age_ms,
        )
        if not all(math.isfinite(x) for x in nums):
            return False
        if quote.bid_price <= 0.0 or quote.ask_price <= quote.bid_price:
            return False
        if quote.bid_size < 0 or quote.ask_size < 0:
            return False
        if ctx.inventory + quote.bid_size > ctx.spec.max_inventory:
            return False
        if ctx.inventory - quote.ask_size < -ctx.spec.max_inventory:
            return False
        post_buy_inv = ctx.inventory + quote.bid_size
        post_sell_inv = ctx.inventory - quote.ask_size
        post_buy_notional = ctx.other_symbols_gross_notional + abs(post_buy_inv) * quote.bid_price
        post_sell_notional = ctx.other_symbols_gross_notional + abs(post_sell_inv) * quote.ask_price
        if quote.bid_size > 0 and abs(post_buy_inv) >= abs(ctx.inventory) and post_buy_notional > max_notional_exposure + 1e-6:
            return False
        if quote.ask_size > 0 and abs(post_sell_inv) >= abs(ctx.inventory) and post_sell_notional > max_notional_exposure + 1e-6:
            return False
        if quote.quote_age_ms > self.config.max_quote_age_ms:
            return False
        return True

    def _withdrawn(
        self,
        *,
        ctx: AdaptiveQuoteContext,
        rec: _SymbolRecoveryState,
        regime: MarketRegime,
        regime_known: bool,
        sym_dv01_util: float,
        port_dv01_util: float,
        reasons: Tuple[str, ...],
        explanation: str,
    ) -> AdaptiveQuoteResult:
        return AdaptiveQuoteResult(
            symbol=ctx.spec.symbol,
            seq=ctx.seq,
            now_ms=ctx.now_ms,
            action=AdaptiveAction.WITHDRAWN,
            effective_regime=regime,
            regime_known=regime_known,
            quote=None,
            rejected=False,
            rejection_reason=None,
            risk_reduction_only=True,
            in_recovery=rec.recovery_progress < 1.0 or rec.cooldown_rem > 0,
            recovery_progress=round(rec.recovery_progress, 4),
            spread_mult=round(self.config.max_spread_mult, 4),
            bid_size_mult=0.0,
            ask_size_mult=0.0,
            inventory_dv01_skew_dollars=0.0,
            portfolio_dv01_util=round(port_dv01_util, 4),
            symbol_dv01_util=round(sym_dv01_util, 4),
            reason_codes=reasons,
            explanation=explanation,
        )

    def _reject(
        self,
        *,
        ctx: AdaptiveQuoteContext,
        rec: _SymbolRecoveryState,
        regime: MarketRegime,
        regime_known: bool,
        reason_code: str,
        explanation: str,
    ) -> AdaptiveQuoteResult:
        return AdaptiveQuoteResult(
            symbol=ctx.spec.symbol,
            seq=ctx.seq,
            now_ms=ctx.now_ms,
            action=AdaptiveAction.REJECTED,
            effective_regime=regime,
            regime_known=regime_known,
            quote=None,
            rejected=True,
            rejection_reason=reason_code,
            risk_reduction_only=False,
            in_recovery=rec.recovery_progress < 1.0 or rec.cooldown_rem > 0,
            recovery_progress=round(rec.recovery_progress, 4),
            spread_mult=0.0,
            bid_size_mult=0.0,
            ask_size_mult=0.0,
            inventory_dv01_skew_dollars=0.0,
            portfolio_dv01_util=0.0,
            symbol_dv01_util=0.0,
            reason_codes=(reason_code,),
            explanation=explanation,
        )
