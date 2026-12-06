from __future__ import annotations

import math
from typing import Dict, Tuple

from .models import BondRiskMetrics, InstrumentSpec, PortfolioDv01Summary


def day_count_year_fraction(
    elapsed_days: int,
    period_days: int = 182,
    frequency: int = 2,
    day_count: str = "ACT/ACT",
) -> float:
    """Compute accrual year fraction for ACT/ACT, ACT/365, ACT/360, or 30/360."""
    if elapsed_days <= 0:
        return 0.0
    dc = day_count.strip().upper()
    if dc == "ACT/365":
        return float(elapsed_days) / 365.0
    if dc == "ACT/360":
        return float(elapsed_days) / 360.0
    if dc == "30/360":
        return min(float(elapsed_days), 360.0 / max(1, frequency)) / 360.0
    # ACT/ACT default
    return float(elapsed_days) / max(1.0, float(period_days) * max(1, frequency))


def compute_accrued_interest(
    coupon_rate: float,
    par_value: float = 100.0,
    frequency: int = 2,
    day_count: str = "ACT/ACT",
    elapsed_days: int = 0,
    period_days: int = 182,
) -> float:
    """Compute bond accrued coupon interest under the instrument's day-count convention."""
    return par_value * coupon_rate * day_count_year_fraction(
        elapsed_days=elapsed_days,
        period_days=period_days,
        frequency=frequency,
        day_count=day_count,
    )


def bond_price_and_derivative(
    ytm: float,
    coupon_rate: float,
    maturity_years: float,
    par_value: float = 100.0,
    frequency: int = 2,
    day_count: str = "ACT/ACT",
    days_since_last_coupon: int = 0,
    period_days: int = 182,
) -> Tuple[float, float]:
    """
    Computes clean fixed-coupon bond price P(y) and analytical first derivative dP/dy.
    Supports semi-annual compounding plus ACT/ACT, ACT/365, ACT/360, and 30/360 accrual/stub adjustments.
    """
    periods = max(1, int(round(maturity_years * frequency)))
    coupon_cf = par_value * (coupon_rate / frequency)
    y_per = ytm / frequency
    base = max(1e-6, 1.0 + y_per)
    elapsed_yr_frac = day_count_year_fraction(
        elapsed_days=days_since_last_coupon,
        period_days=period_days,
        frequency=frequency,
        day_count=day_count,
    )
    elapsed_period_frac = min(0.9999, max(0.0, elapsed_yr_frac * frequency))

    dirty_price = 0.0
    dp_dy = 0.0
    for k in range(1, periods + 1):
        cf = coupon_cf + (par_value if k == periods else 0.0)
        eff_k = float(k) - elapsed_period_frac
        disc = base ** (-eff_k)
        dirty_price += cf * disc
        dp_dy += -eff_k * cf * (base ** (-eff_k - 1.0)) / frequency

    accrued = par_value * coupon_rate * elapsed_yr_frac if days_since_last_coupon > 0 else 0.0
    return dirty_price - accrued, dp_dy


def solve_ytm_newton_raphson(
    market_price: float,
    coupon_bps: int,
    maturity_years: float,
    par_value: float = 100.0,
    frequency: int = 2,
    tol: float = 1e-9,
    max_iter: int = 50,
    day_count: str = "ACT/ACT",
    days_since_last_coupon: int = 0,
) -> float:
    """
    Solves Yield-to-Maturity (decimal annualized) for a fixed-income bond
    using safeguarded Newton-Raphson with bisection fallback.
    """
    coupon_rate = coupon_bps / 10000.0
    target = max(1.0, market_price)
    y = max(0.0005, coupon_rate)

    low, high = -0.05, 0.60
    for _ in range(max_iter):
        p, dp_dy = bond_price_and_derivative(
            y,
            coupon_rate,
            maturity_years,
            par_value=par_value,
            frequency=frequency,
            day_count=day_count,
            days_since_last_coupon=days_since_last_coupon,
        )
        diff = p - target
        if abs(diff) < tol:
            return y

        if diff > 0:
            low = max(low, y)
        else:
            high = min(high, y)

        if abs(dp_dy) < 1e-10:
            y = 0.5 * (low + high)
            continue

        candidate = y - diff / dp_dy
        if candidate <= low or candidate >= high or not math.isfinite(candidate):
            y = 0.5 * (low + high)
        else:
            y = candidate

    return y


def compute_bond_risk_metrics(
    spec: InstrumentSpec,
    clean_price: float,
    inventory: int,
) -> BondRiskMetrics:
    """
    Computes YTM (%), Macaulay duration, Modified duration, unit DV01, and position DV01.
    unit_dv01 = dollar price change per +1bp yield move (positive magnitude per 1 bond unit).
    """
    coupon_rate = spec.coupon_bps / 10000.0
    ytm = solve_ytm_newton_raphson(
        market_price=clean_price,
        coupon_bps=spec.coupon_bps,
        maturity_years=spec.maturity_years,
        par_value=spec.par_value,
        frequency=spec.frequency,
    )

    periods = max(1, int(round(spec.maturity_years * spec.frequency)))
    coupon_cf = spec.par_value * (coupon_rate / spec.frequency)
    base = max(1e-6, 1.0 + ytm / spec.frequency)

    pv_weighted_t = 0.0
    pv_total = 0.0
    for k in range(1, periods + 1):
        cf = coupon_cf + (spec.par_value if k == periods else 0.0)
        pv = cf * (base ** (-k))
        t_years = k / spec.frequency
        pv_total += pv
        pv_weighted_t += t_years * pv

    macaulay_dur = pv_weighted_t / max(1e-9, pv_total)
    modified_dur = macaulay_dur / max(1e-6, 1.0 + ytm / spec.frequency)
    unit_dv01 = (modified_dur * clean_price) / 10000.0
    position_dv01 = inventory * unit_dv01

    return BondRiskMetrics(
        symbol=spec.symbol,
        clean_price=round(clean_price, 6),
        ytm_pct=round(ytm * 100.0, 4),
        macaulay_duration=round(macaulay_dur, 4),
        modified_duration=round(modified_dur, 4),
        unit_dv01=round(unit_dv01, 6),
        inventory=inventory,
        position_dv01=round(position_dv01, 4),
        abs_dv01=round(abs(position_dv01), 4),
    )


def compute_portfolio_dv01(
    specs: Dict[str, InstrumentSpec],
    prices: Dict[str, float],
    inventories: Dict[str, int],
) -> PortfolioDv01Summary:
    by_symbol: Dict[str, BondRiskMetrics] = {}
    net_dv01 = 0.0
    gross_dv01 = 0.0

    for sym, spec in specs.items():
        px = prices.get(sym, spec.ref_price)
        inv = inventories.get(sym, 0)
        metrics = compute_bond_risk_metrics(spec, px, inv)
        by_symbol[sym] = metrics
        net_dv01 += metrics.position_dv01
        gross_dv01 += metrics.abs_dv01

    return PortfolioDv01Summary(
        net_dv01=round(net_dv01, 4),
        gross_dv01=round(gross_dv01, 4),
        by_symbol=by_symbol,
    )
