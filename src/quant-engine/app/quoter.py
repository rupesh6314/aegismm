from __future__ import annotations

import math
from typing import Dict, Literal

from .bond_analytics import compute_bond_risk_metrics, solve_ytm_newton_raphson
from .market_sim import round_to_tick
from .models import InstrumentSpec, QuoteEvent


class AvellanedaStoikovQuoter:
    """
    Exact Avellaneda-Stoikov market-making model adapted for fixed-income quoting:
      r(s, q, t) = s - q * gamma * sigma_p^2 * (T - t)
      delta_sum  = gamma * sigma_p^2 * (T - t) + (2 / gamma) * ln(1 + gamma / kappa)
      bid = r - delta_sum / 2,  ask = r + delta_sum / 2
    Includes YTM conversion (Newton-Raphson) and unit/position DV01 per quote.
    """

    def __init__(
        self,
        gamma: float = 0.30,
        kappa: float = 25.0,
        horizon_years: float = 5e-5,
        inv_throttle_ratio: float = 0.85,
        inv_soft_skew_ratio: float = 0.50,
    ) -> None:
        self.gamma = gamma
        self.kappa = kappa
        self.horizon_years = horizon_years
        self.inv_throttle_ratio = inv_throttle_ratio
        self.inv_soft_skew_ratio = inv_soft_skew_ratio
        self.last_quotes: Dict[str, QuoteEvent] = {}

    def compute_quote(
        self,
        spec: InstrumentSpec,
        seq: int,
        true_fair_value: float,
        perceived_fair_value: float,
        vol_annual: float,
        inventory: int,
        perceived_source_ts_ms: int,
        now_ms: int,
        adaptive_spread_mult: float = 1.0,
        halted: bool = False,
        freeze_quotes: bool = False,
        imbalance: float = 0.0,
        include_bond_analytics: bool = True,
    ) -> QuoteEvent:
        prev = self.last_quotes.get(spec.symbol)
        if include_bond_analytics:
            risk = compute_bond_risk_metrics(spec, true_fair_value, inventory)
            risk_ytm = risk.ytm_pct
            risk_unit_dv01 = risk.unit_dv01
            risk_pos_dv01 = risk.position_dv01
        else:
            risk_ytm = 0.0
            risk_unit_dv01 = 0.0
            risk_pos_dv01 = 0.0

        if halted:
            bid_px = round_to_tick(perceived_fair_value - spec.tick_size * 10, spec.tick_size)
            ask_px = round_to_tick(perceived_fair_value + spec.tick_size * 10, spec.tick_size)
            bid_ytm_h = (
                round(
                    solve_ytm_newton_raphson(
                        bid_px,
                        spec.coupon_bps,
                        spec.maturity_years,
                        par_value=spec.par_value,
                        frequency=spec.frequency,
                    )
                    * 100.0,
                    4,
                )
                if include_bond_analytics
                else 0.0
            )
            ask_ytm_h = (
                round(
                    solve_ytm_newton_raphson(
                        ask_px,
                        spec.coupon_bps,
                        spec.maturity_years,
                        par_value=spec.par_value,
                        frequency=spec.frequency,
                    )
                    * 100.0,
                    4,
                )
                if include_bond_analytics
                else 0.0
            )
            return QuoteEvent(
                seq=seq,
                symbol=spec.symbol,
                bid_price=bid_px,
                ask_price=ask_px,
                bid_size=0,
                ask_size=0,
                bid_ytm_pct=bid_ytm_h,
                ask_ytm_pct=ask_ytm_h,
                fair_ytm_pct=risk_ytm,
                unit_dv01=risk_unit_dv01,
                position_dv01=risk_pos_dv01,
                reservation_price=round(perceived_fair_value, 6),
                fair_value=round(true_fair_value, 6),
                perceived_fair_value=round(perceived_fair_value, 6),
                spread_bps=0.0,
                inventory=inventory,
                volatility_annual=round(vol_annual, 6),
                quote_age_ms=0.0,
                quote_issued_ts_ms=now_ms,
                status="HALTED",
                ts_ms=now_ms,
            )

        if freeze_quotes and prev is not None and prev.status != "HALTED":
            frozen_issued_ts = prev.quote_issued_ts_ms if prev.quote_issued_ts_ms > 0 else prev.ts_ms
            return prev.model_copy(
                update={
                    "seq": seq,
                    "fair_value": round(true_fair_value, 6),
                    "fair_ytm_pct": risk_ytm,
                    "unit_dv01": risk_unit_dv01,
                    "position_dv01": risk_pos_dv01,
                    "quote_age_ms": float(max(0, now_ms - frozen_issued_ts)),
                    "quote_issued_ts_ms": frozen_issued_ts,
                    "status": "FROZEN",
                }
            )

        # Dollar volatility sigma_p = s * sigma_annual
        sigma_p = max(0.05, perceived_fair_value * vol_annual)
        var_tau = (sigma_p ** 2) * self.horizon_years

        # Avellaneda-Stoikov reservation price & optimal total spread
        reservation = perceived_fair_value - inventory * self.gamma * var_tau
        reservation += imbalance * spec.tick_size * 0.5

        optimal_total_spread = self.gamma * var_tau + (2.0 / self.gamma) * math.log(
            1.0 + (self.gamma / self.kappa)
        )
        half_spread = max(spec.tick_size, 0.5 * optimal_total_spread * adaptive_spread_mult)

        bid_price = round_to_tick(reservation - half_spread, spec.tick_size)
        ask_price = round_to_tick(reservation + half_spread, spec.tick_size)
        if ask_price <= bid_price:
            ask_price = round_to_tick(bid_price + spec.tick_size, spec.tick_size)

        inv_ratio = abs(inventory) / max(1, spec.max_inventory)
        bid_size = spec.lot_size
        ask_size = spec.lot_size
        status: Literal["ACTIVE", "THROTTLED", "HALTED", "FROZEN"] = "ACTIVE"

        if inventory >= int(spec.max_inventory * self.inv_throttle_ratio):
            bid_size = 0
            ask_size = spec.lot_size * 2
            status = "THROTTLED"
        elif inventory <= -int(spec.max_inventory * self.inv_throttle_ratio):
            ask_size = 0
            bid_size = spec.lot_size * 2
            status = "THROTTLED"
        elif inv_ratio > self.inv_soft_skew_ratio:
            if inventory > 0:
                bid_size = max(1, spec.lot_size // 2)
            else:
                ask_size = max(1, spec.lot_size // 2)

        mid = 0.5 * (bid_price + ask_price)
        spread_bps = ((ask_price - bid_price) / max(1e-6, mid)) * 10000.0
        quote_age_ms = float(max(0, now_ms - perceived_source_ts_ms))

        bid_ytm = (
            solve_ytm_newton_raphson(
                bid_price,
                spec.coupon_bps,
                spec.maturity_years,
                par_value=spec.par_value,
                frequency=spec.frequency,
            )
            * 100.0
            if include_bond_analytics
            else 0.0
        )
        ask_ytm = (
            solve_ytm_newton_raphson(
                ask_price,
                spec.coupon_bps,
                spec.maturity_years,
                par_value=spec.par_value,
                frequency=spec.frequency,
            )
            * 100.0
            if include_bond_analytics
            else 0.0
        )

        if include_bond_analytics:
            quote = QuoteEvent(
                seq=seq,
                symbol=spec.symbol,
                bid_price=bid_price,
                ask_price=ask_price,
                bid_size=bid_size,
                ask_size=ask_size,
                bid_ytm_pct=round(bid_ytm, 4),
                ask_ytm_pct=round(ask_ytm, 4),
                fair_ytm_pct=risk_ytm,
                unit_dv01=risk_unit_dv01,
                position_dv01=risk_pos_dv01,
                reservation_price=round(reservation, 6),
                fair_value=round(true_fair_value, 6),
                perceived_fair_value=round(perceived_fair_value, 6),
                spread_bps=round(spread_bps, 4),
                inventory=inventory,
                volatility_annual=round(vol_annual, 6),
                quote_age_ms=round(quote_age_ms, 3),
                quote_issued_ts_ms=int(perceived_source_ts_ms),
                status=status,
                ts_ms=now_ms,
            )
        else:
            quote = QuoteEvent.model_construct(
                quote_id=f"fast-{seq}-{spec.symbol}",
                seq=seq,
                symbol=spec.symbol,
                bid_price=bid_price,
                ask_price=ask_price,
                bid_size=bid_size,
                ask_size=ask_size,
                bid_ytm_pct=0.0,
                ask_ytm_pct=0.0,
                fair_ytm_pct=0.0,
                unit_dv01=0.0,
                position_dv01=0.0,
                reservation_price=round(reservation, 6),
                fair_value=round(true_fair_value, 6),
                perceived_fair_value=round(perceived_fair_value, 6),
                spread_bps=round(spread_bps, 4),
                inventory=inventory,
                volatility_annual=round(vol_annual, 6),
                quote_age_ms=round(quote_age_ms, 3),
                quote_issued_ts_ms=int(perceived_source_ts_ms),
                status=status,
                ts_ms=now_ms,
            )
        self.last_quotes[spec.symbol] = quote
        return quote
