from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from .bond_analytics import solve_ytm_newton_raphson
from .models import InstrumentSpec


@dataclass(frozen=True)
class PortPolicyConfig:
    initial_capital: float = 10000.0
    default_max_inventory: int = 150
    max_inventory_by_symbol: Optional[Mapping[str, int]] = None
    max_notional_exposure: float = 55000.0
    max_drawdown_pct: float = 0.15
    max_toxic_fill_rate: float = 0.45
    warn_toxic_fill_rate: float = 0.25
    toxic_min_samples: int = 8
    warn_spread_mult: float = 1.65
    crit_spread_mult: float = 2.6
    max_quote_age_ms: float = 500.0
    max_clock_skew_ms: float = 250.0
    fat_finger_mode: str = "price_pct"
    max_price_band_pct: float = 0.05
    max_yield_band_bps: float = 50.0
    blackout_utc_windows: Sequence[Tuple[str, str]] = ()


@dataclass(frozen=True)
class PortPositionState:
    symbol: str
    inventory: int
    avg_cost: float
    realized_pnl: float
    mtm_pnl: float
    last_mid: float


@dataclass(frozen=True)
class PortFillInput:
    symbol: str
    side: str
    fill_price: float
    quantity: int
    mid_price_at_fill: float
    counterparty_type: str
    quote_age_ms: float
    ts_ms: int
    quote_issued_ts_ms: Optional[float] = None


@dataclass(frozen=True)
class PortEvalResult:
    allowed: bool
    trigger_kill_switch: bool
    adaptive_spread_mult: float
    rule_codes: Tuple[str, ...]


def _is_within_utc_blackout(ts_ms: int, windows: Sequence[Tuple[str, str]]) -> bool:
    if not windows:
        return False
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    hhmm = f"{dt.hour:02d}:{dt.minute:02d}"
    return any(start <= hhmm <= end for start, end in windows)


def evaluate_fill_python_port(
    fill: PortFillInput,
    *,
    policy: PortPolicyConfig,
    positions: Mapping[str, PortPositionState],
    instruments: Mapping[str, InstrumentSpec],
    halted: bool,
    blackout_active: bool,
    total_equity_pnl: float,
    peak_equity_pnl: float,
    rolling_toxic_fill_rate: float,
    settled_sample_count: int,
    gateway_now_ms: Optional[float] = None,
    telemetry_stale: bool = False,
    symbol_telemetry_stale: bool = False,
    ingress_now_ms: Optional[float] = None,
) -> PortEvalResult:
    """Exact Python port of TypeScript InvariantValidator.evaluateFill() for parity & benchmarking."""
    violations: List[str] = []

    def _is_finite_num(v: object) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))

    def _is_finite_int(v: object) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    input_valid = (
        isinstance(fill.symbol, str)
        and len(fill.symbol.strip()) > 0
        and fill.side in ("BUY", "SELL")
        and _is_finite_num(fill.fill_price)
        and float(fill.fill_price) > 0.0
        and _is_finite_num(fill.mid_price_at_fill)
        and float(fill.mid_price_at_fill) > 0.0
        and _is_finite_int(fill.quantity)
        and int(fill.quantity) > 0
        and _is_finite_num(fill.quote_age_ms)
        and float(fill.quote_age_ms) >= 0.0
        and _is_finite_num(fill.ts_ms)
        and float(fill.ts_ms) > 0.0
        and _is_finite_num(total_equity_pnl)
        and _is_finite_num(peak_equity_pnl)
        and (
            fill.quote_issued_ts_ms is None
            or (_is_finite_num(fill.quote_issued_ts_ms) and float(fill.quote_issued_ts_ms) > 0.0)
        )
    )
    if not input_valid:
        return PortEvalResult(
            allowed=False,
            trigger_kill_switch=False,
            adaptive_spread_mult=1.0,
            rule_codes=("INVALID_INPUT",),
        )

    allowed = True
    trigger_kill_switch = False
    adaptive_spread_mult = 1.0

    existing_pos = positions.get(
        fill.symbol,
        PortPositionState(
            symbol=fill.symbol,
            inventory=0,
            avg_cost=fill.mid_price_at_fill,
            realized_pnl=0.0,
            mtm_pnl=0.0,
            last_mid=fill.mid_price_at_fill,
        ),
    )

    # 0. UNKNOWN_INSTRUMENT
    instrument = instruments.get(fill.symbol)
    if instrument is None:
        allowed = False
        violations.append("UNKNOWN_INSTRUMENT")

    delta_qty = fill.quantity if fill.side == "BUY" else -fill.quantity
    projected_inv = existing_pos.inventory + delta_qty
    is_risk_reducing = abs(projected_inv) < abs(existing_pos.inventory)

    # 1. KILL_SWITCH_ACTIVE
    if halted:
        allowed = False
        violations.append("KILL_SWITCH_ACTIVE")

    # 1b. CLOCK_SKEW_EXCEEDED (measured at ingress before internal DB lock queue waiting)
    authoritative_quote_age_ms = float(fill.quote_age_ms)
    if fill.quote_issued_ts_ms is not None:
        if fill.quote_issued_ts_ms <= 0 or fill.quote_issued_ts_ms != fill.quote_issued_ts_ms:
            allowed = False
            violations.append("CLOCK_SKEW_EXCEEDED")
        else:
            gw_now = float(gateway_now_ms) if gateway_now_ms is not None else float(fill.ts_ms)
            skew_now = float(ingress_now_ms) if ingress_now_ms is not None else gw_now
            observed_skew_ms = skew_now - (float(fill.quote_issued_ts_ms) + float(fill.quote_age_ms))
            if abs(observed_skew_ms) > policy.max_clock_skew_ms:
                allowed = False
                violations.append("CLOCK_SKEW_EXCEEDED")
            authoritative_quote_age_ms = max(float(fill.quote_age_ms), skew_now - float(fill.quote_issued_ts_ms))

    # 2. STALE_QUOTE_TTL
    if authoritative_quote_age_ms > policy.max_quote_age_ms:
        allowed = False
        violations.append("STALE_QUOTE_TTL")

    # 3. MAX_INVENTORY_PER_ASSET
    inv_map: Mapping[str, int] = policy.max_inventory_by_symbol or {}
    max_inv = inv_map.get(fill.symbol, policy.default_max_inventory)
    if abs(projected_inv) > max_inv and not is_risk_reducing:
        allowed = False
        violations.append("MAX_INVENTORY_PER_ASSET")

    # 4. MAX_NOTIONAL_EXPOSURE
    projected_gross_notional = 0.0
    for sym, pos in positions.items():
        inv = projected_inv if sym == fill.symbol else pos.inventory
        px = fill.fill_price if sym == fill.symbol else (pos.last_mid or fill.mid_price_at_fill)
        projected_gross_notional += abs(inv * px)
    if fill.symbol not in positions:
        projected_gross_notional += abs(projected_inv * fill.fill_price)
    if projected_gross_notional > policy.max_notional_exposure and not is_risk_reducing:
        allowed = False
        violations.append("MAX_NOTIONAL_EXPOSURE")

    # 5. MAX_DRAWDOWN_KILL_SWITCH
    peak_capital = max(policy.initial_capital, policy.initial_capital + peak_equity_pnl)
    current_capital = policy.initial_capital + total_equity_pnl
    drawdown_pct = max(0.0, (peak_capital - current_capital) / peak_capital)
    if drawdown_pct > policy.max_drawdown_pct:
        allowed = False
        trigger_kill_switch = True
        violations.append("MAX_DRAWDOWN_KILL_SWITCH")

    # 6. FAT_FINGER_PRICE_BAND
    if policy.fat_finger_mode == "yield_bps":
        if instrument is None:
            allowed = False
            violations.append("FAT_FINGER_PRICE_BAND")
        else:
            fill_ytm_pct = (
                solve_ytm_newton_raphson(
                    fill.fill_price,
                    instrument.coupon_bps,
                    instrument.maturity_years,
                    par_value=instrument.par_value,
                    frequency=instrument.frequency,
                )
                * 100.0
            )
            mid_ytm_pct = (
                solve_ytm_newton_raphson(
                    fill.mid_price_at_fill,
                    instrument.coupon_bps,
                    instrument.maturity_years,
                    par_value=instrument.par_value,
                    frequency=instrument.frequency,
                )
                * 100.0
            )
            if abs(fill_ytm_pct - mid_ytm_pct) * 100.0 > policy.max_yield_band_bps:
                allowed = False
                violations.append("FAT_FINGER_PRICE_BAND")
    else:
        deviation_pct = abs(fill.fill_price - fill.mid_price_at_fill) / max(1e-6, fill.mid_price_at_fill)
        if deviation_pct > policy.max_price_band_pct:
            allowed = False
            violations.append("FAT_FINGER_PRICE_BAND")

    # 7. MARKET_BLACKOUT_WINDOW
    if blackout_active or _is_within_utc_blackout(fill.ts_ms, policy.blackout_utc_windows):
        allowed = False
        violations.append("MARKET_BLACKOUT_WINDOW")

    # 8. MAX_TOXIC_FILL_RATE (label-free, observable telemetry & fail-closed stale guard)
    telemetry_invalid = (
        (not math.isfinite(rolling_toxic_fill_rate))
        or rolling_toxic_fill_rate < 0.0
        or rolling_toxic_fill_rate > 1.0
        or settled_sample_count < 0
    )
    telemetry_unavailable = telemetry_invalid or telemetry_stale or symbol_telemetry_stale

    if telemetry_unavailable:
        adaptive_spread_mult = max(adaptive_spread_mult, policy.crit_spread_mult)
        if not is_risk_reducing:
            allowed = False
            violations.append("MAX_TOXIC_FILL_RATE")
    elif settled_sample_count >= policy.toxic_min_samples:
        if rolling_toxic_fill_rate >= policy.max_toxic_fill_rate:
            adaptive_spread_mult = policy.crit_spread_mult
            if not is_risk_reducing:
                allowed = False
                violations.append("MAX_TOXIC_FILL_RATE")
        elif rolling_toxic_fill_rate >= policy.warn_toxic_fill_rate:
            adaptive_spread_mult = policy.warn_spread_mult

    return PortEvalResult(
        allowed=allowed,
        trigger_kill_switch=trigger_kill_switch,
        adaptive_spread_mult=adaptive_spread_mult,
        rule_codes=tuple(violations),
    )
