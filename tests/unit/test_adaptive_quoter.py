from __future__ import annotations

import copy
import math

from app.adaptive_quoter import (
    AdaptiveAction,
    AdaptiveQuoteContext,
    AdaptiveQuoter,
    AdaptiveQuoterConfig,
)
from app.models import InstrumentSpec
from app.quoter import AvellanedaStoikovQuoter
from app.regime_detector import MarketRegime, RegimeDecision, RegimeFeatures


def _spec(
    *,
    symbol: str = "CORP-AAA-5Y",
    coupon_bps: int = 720,
    maturity_years: float = 5.0,
    max_inventory: int = 150,
    lot_size: int = 10,
) -> InstrumentSpec:
    return InstrumentSpec(
        symbol=symbol,
        name=f"Test {symbol}",
        sector="CORP",
        coupon_bps=coupon_bps,
        maturity_years=maturity_years,
        tick_size=0.01,
        lot_size=lot_size,
        max_inventory=max_inventory,
        ref_price=100.0,
        base_vol_annual=0.048,
    )


def _decision(
    regime: MarketRegime,
    *,
    symbol: str = "CORP-AAA-5Y",
    seq: int = 1,
    now_ms: int = 1000,
    eff_vol_ratio: float = 1.0,
    vol_accel: float = 1.0,
    age_ms: float = 10.0,
) -> RegimeDecision:
    feat = RegimeFeatures(
        realized_vol_annual=0.048 * eff_vol_ratio,
        realized_vol_ratio=eff_vol_ratio,
        reported_vol_ratio=eff_vol_ratio,
        effective_vol_ratio=eff_vol_ratio,
        vol_acceleration=vol_accel,
        tick_return_bps=0.0,
        window_move_bps=0.0,
        return_zscore=0.0,
        jump_intensity=0.0,
        spread_ratio=1.0,
        depth_ratio=1.0,
        abs_imbalance=0.0,
        ewma_imbalance=0.0,
        update_freq_ratio=1.0,
        market_data_age_ms=age_ms,
        worst_markout_bps=1.0,
        toxic_rate=0.10,
        inv_util_ratio=0.0,
        dv01_util_ratio=0.0,
        telemetry_missing=False,
    )
    return RegimeDecision(
        symbol=symbol,
        seq=seq,
        now_ms=now_ms,
        regime=regime,
        previous_regime=MarketRegime.NORMAL,
        raw_candidate_regime=regime,
        confidence=0.90,
        ticks_in_regime=3,
        features=feat,
        regime_scores={r: (0.90 if r == regime else 0.05) for r in MarketRegime},
        active_signals=(regime.value,),
        transition_reason=f"TEST_{regime.value}",
    )


def _ctx(
    *,
    regime: MarketRegime | None = MarketRegime.NORMAL,
    spec: InstrumentSpec | None = None,
    seq: int = 1,
    now_ms: int = 1000,
    perceived_source_ts_ms: int = 990,
    true_fv: float = 100.0,
    perceived_fv: float = 100.0,
    vol_annual: float = 0.048,
    inventory: int = 0,
    other_notional: float = 0.0,
    portfolio_net_dv01: float = 0.0,
    portfolio_gross_dv01: float = 0.0,
    drawdown_pct: float = 0.0,
    halted: bool = False,
    imbalance: float = 0.0,
    spread_bps: float | None = 6.0,
    book_depth: float | None = 100.0,
    toxic_fill_rate: float | None = 0.10,
    settled_toxic_samples: int = 10,
    overdue_unsettled_count: int = 0,
    toxicity_stale: bool = False,
    markout_100: float | None = 1.5,
    markout_500: float | None = 2.0,
    markout_1000: float | None = 2.0,
    eff_vol_ratio: float = 1.0,
) -> AdaptiveQuoteContext:
    sp = spec or _spec()
    dec = _decision(regime, symbol=sp.symbol, seq=seq, now_ms=now_ms, eff_vol_ratio=eff_vol_ratio) if regime is not None else None
    return AdaptiveQuoteContext(
        spec=sp,
        seq=seq,
        now_ms=now_ms,
        true_fair_value=true_fv,
        perceived_fair_value=perceived_fv,
        vol_annual=vol_annual,
        perceived_source_ts_ms=perceived_source_ts_ms,
        inventory=inventory,
        other_symbols_gross_notional=other_notional,
        portfolio_net_dv01=portfolio_net_dv01,
        portfolio_gross_dv01=portfolio_gross_dv01,
        current_drawdown_pct=drawdown_pct,
        halted=halted,
        imbalance=imbalance,
        spread_bps=spread_bps,
        book_depth=book_depth,
        toxic_fill_rate=toxic_fill_rate,
        settled_toxic_samples=settled_toxic_samples,
        overdue_unsettled_count=overdue_unsettled_count,
        toxicity_stale=toxicity_stale,
        markout_100_bps=markout_100,
        markout_500_bps=markout_500,
        markout_1000_bps=markout_1000,
        regime_decision=dec,
    )


def test_1_and_2_calm_competitive_and_normal_standard_quoting() -> None:
    aq = AdaptiveQuoter()
    res_norm = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=1))
    res_calm = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, seq=2))
    assert res_norm.action == AdaptiveAction.STANDARD
    assert res_calm.action == AdaptiveAction.COMPETITIVE
    assert res_norm.quote is not None and res_calm.quote is not None
    assert res_calm.spread_mult < res_norm.spread_mult
    assert res_calm.quote.spread_bps <= res_norm.quote.spread_bps
    assert res_calm.quote.spread_bps >= aq.config.min_fee_edge_bps
    assert res_calm.quote.bid_size >= res_norm.quote.bid_size
    assert res_norm.quote.status == "ACTIVE"


def test_3_high_volatility_defensive_quoting() -> None:
    aq = AdaptiveQuoter()
    norm = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=1))
    hv = aq.adapt_quote(
        _ctx(regime=MarketRegime.HIGH_VOLATILITY, seq=2, vol_annual=0.14, eff_vol_ratio=2.8)
    )
    assert norm.quote is not None and hv.quote is not None
    assert hv.action == AdaptiveAction.DEFENSIVE
    assert hv.quote.spread_bps > norm.quote.spread_bps
    assert hv.quote.bid_size < norm.quote.bid_size
    assert hv.quote.ask_size < norm.quote.ask_size


def test_4_price_jump_quote_withdrawal_and_unwind_protection() -> None:
    aq = AdaptiveQuoter()
    res_flat = aq.adapt_quote(_ctx(regime=MarketRegime.PRICE_JUMP, seq=1, inventory=0))
    assert res_flat.action == AdaptiveAction.WITHDRAWN
    assert res_flat.quote is None

    res_long = aq.adapt_quote(_ctx(regime=MarketRegime.PRICE_JUMP, seq=2, inventory=40))
    assert res_long.action == AdaptiveAction.RISK_REDUCTION
    assert res_long.quote is not None
    assert res_long.quote.bid_size == 0
    assert res_long.quote.ask_size > 0
    assert res_long.quote.status == "THROTTLED"


def test_5_predator_flow_defensive_sizing_and_asymmetric_imbalance() -> None:
    aq = AdaptiveQuoter()
    res = aq.adapt_quote(
        _ctx(
            regime=MarketRegime.PREDATOR_FLOW,
            seq=1,
            imbalance=0.75,
            markout_100=-2.2,
            now_ms=1160,
            perceived_source_ts_ms=1000,
        )
    )
    assert res.quote is not None
    assert res.action == AdaptiveAction.SELECTIVE_WITHDRAW or res.action == AdaptiveAction.DEFENSIVE
    assert res.spread_mult >= 1.50
    assert res.quote.ask_size <= res.quote.bid_size


def test_6_toxic_flow_spread_and_size_adjustments() -> None:
    aq = AdaptiveQuoter()
    norm = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=1))
    tox = aq.adapt_quote(
        _ctx(
            regime=MarketRegime.TOXIC_FLOW,
            seq=2,
            toxic_fill_rate=0.52,
            settled_toxic_samples=16,
            markout_500=-4.2,
            imbalance=-0.65,
        )
    )
    assert norm.quote is not None and tox.quote is not None
    assert tox.spread_mult > 2.2
    assert tox.quote.spread_bps > norm.quote.spread_bps * 2.0
    assert tox.quote.bid_size < tox.quote.ask_size
    assert tox.quote.ask_size < norm.quote.ask_size


def test_7_liquidity_stress_behavior() -> None:
    aq = AdaptiveQuoter()
    res = aq.adapt_quote(
        _ctx(
            regime=MarketRegime.LIQUIDITY_STRESS,
            seq=1,
            spread_bps=16.0,
            book_depth=30.0,
        )
    )
    assert res.quote is not None
    assert res.action == AdaptiveAction.DEFENSIVE
    assert res.spread_mult > 1.75
    assert res.quote.bid_size <= 4
    assert res.quote.ask_size <= 4


def test_8_and_9_flash_crash_and_extreme_crash_risk_reduction_and_withdrawal() -> None:
    aq = AdaptiveQuoter()
    fc_short = aq.adapt_quote(_ctx(regime=MarketRegime.FLASH_CRASH, seq=1, inventory=-50))
    assert fc_short.action == AdaptiveAction.RISK_REDUCTION
    assert fc_short.risk_reduction_only is True
    assert fc_short.quote is not None
    assert fc_short.quote.ask_size == 0
    assert fc_short.quote.bid_size > 0

    fc_flat = aq.adapt_quote(_ctx(regime=MarketRegime.FLASH_CRASH, seq=2, inventory=0))
    assert fc_flat.action == AdaptiveAction.WITHDRAWN
    assert fc_flat.quote is None

    ext_flat = aq.adapt_quote(_ctx(regime=MarketRegime.EXTREME_CRASH, seq=3, inventory=0))
    assert ext_flat.action == AdaptiveAction.WITHDRAWN
    assert ext_flat.quote is None

    ext_long = aq.adapt_quote(_ctx(regime=MarketRegime.EXTREME_CRASH, seq=4, inventory=30))
    assert ext_long.action == AdaptiveAction.RISK_REDUCTION
    assert ext_long.quote is not None and ext_long.quote.bid_size == 0 and ext_long.quote.ask_size > 0


def test_10_data_stale_quote_rejection() -> None:
    aq = AdaptiveQuoter()
    res_regime = aq.adapt_quote(_ctx(regime=MarketRegime.DATA_STALE, seq=1))
    assert res_regime.rejected is True
    assert res_regime.quote is None
    assert res_regime.action == AdaptiveAction.REJECTED

    res_age = aq.adapt_quote(
        _ctx(regime=MarketRegime.NORMAL, seq=2, now_ms=2000, perceived_source_ts_ms=1400)
    )
    assert res_age.rejected is True
    assert res_age.quote is None
    assert res_age.rejection_reason == "DATA_STALE_QUOTE_REJECTED"


def test_11_and_12_long_and_short_inventory_skew_and_throttling() -> None:
    aq = AdaptiveQuoter()
    flat = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=1, inventory=0))
    long_res = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=2, inventory=90))
    short_res = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=3, inventory=-90))

    assert flat.quote and long_res.quote and short_res.quote
    assert long_res.quote.reservation_price < flat.quote.reservation_price
    assert short_res.quote.reservation_price > flat.quote.reservation_price
    assert long_res.quote.bid_size < long_res.quote.ask_size
    assert short_res.quote.ask_size < short_res.quote.bid_size

    # Throttle threshold >= 85% inventory halts risk-increasing side
    near_max = aq.adapt_quote(_ctx(regime=MarketRegime.NORMAL, seq=4, inventory=130))
    assert near_max.quote is not None
    assert near_max.quote.bid_size == 0
    assert near_max.quote.ask_size > 0


def test_13_high_dv01_exposure_increases_protection_over_short_bond() -> None:
    aq = AdaptiveQuoter()
    bond_2y = _spec(symbol="GOVT-2Y", maturity_years=2.0, max_inventory=250)
    bond_15y = _spec(symbol="INFRA-15Y", maturity_years=15.0, max_inventory=120)

    res_2y = aq.adapt_quote(_ctx(spec=bond_2y, regime=MarketRegime.NORMAL, seq=1, inventory=40, portfolio_net_dv01=1.0, portfolio_gross_dv01=2.0))
    res_15y = aq.adapt_quote(_ctx(spec=bond_15y, regime=MarketRegime.NORMAL, seq=2, inventory=40, portfolio_net_dv01=18.0, portfolio_gross_dv01=22.0))

    assert res_2y.quote and res_15y.quote
    assert abs(res_15y.inventory_dv01_skew_dollars) > abs(res_2y.inventory_dv01_skew_dollars)
    assert res_15y.symbol_dv01_util > res_2y.symbol_dv01_util
    assert res_15y.quote.bid_size <= res_2y.quote.bid_size


def test_14_and_15_and_unknown_regime_missing_telemetry_never_loosens_risk() -> None:
    aq = AdaptiveQuoter()
    clean_calm = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, seq=1))
    miss_tox = aq.adapt_quote(
        _ctx(
            regime=MarketRegime.CALM,
            seq=2,
            toxic_fill_rate=None,
            settled_toxic_samples=0,
            markout_500=None,
        )
    )
    miss_liq = aq.adapt_quote(
        _ctx(regime=MarketRegime.CALM, seq=3, spread_bps=None, book_depth=None)
    )
    unknown_reg = aq.adapt_quote(_ctx(regime=None, seq=4))

    assert clean_calm.quote and miss_tox.quote and miss_liq.quote and unknown_reg.quote
    assert miss_tox.spread_mult >= aq.config.missing_telemetry_spread_floor
    assert miss_tox.quote.bid_size < clean_calm.quote.bid_size
    assert miss_liq.spread_mult >= aq.config.missing_telemetry_spread_floor
    assert miss_liq.quote.bid_size < clean_calm.quote.bid_size
    assert unknown_reg.effective_regime == MarketRegime.NORMAL
    assert unknown_reg.regime_known is False
    assert unknown_reg.spread_mult >= aq.config.unknown_regime_spread_mult


def test_16_non_finite_values_fail_closed() -> None:
    aq = AdaptiveQuoter()
    for bad_ctx in (
        _ctx(true_fv=float("nan")),
        _ctx(perceived_fv=float("inf")),
        _ctx(vol_annual=float("nan")),
        _ctx(imbalance=float("-inf")),
        _ctx(book_depth=float("nan")),
        _ctx(toxic_fill_rate=float("nan")),
    ):
        res = aq.adapt_quote(bad_ctx)
        assert res.rejected is True
        assert res.quote is None


def test_17_maximum_risk_limit_enforcement() -> None:
    aq = AdaptiveQuoter()
    # Halt / Drawdown lock
    dd_res = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, drawdown_pct=0.15))
    assert dd_res.rejected is True and dd_res.quote is None

    # Portfolio notional cap enforcement (remaining headroom = $500 -> max 5 units @ 100)
    cap_res = aq.adapt_quote(
        _ctx(regime=MarketRegime.NORMAL, inventory=0, other_notional=54500.0)
    )
    assert cap_res.quote is not None
    assert cap_res.quote.bid_size <= 5
    assert cap_res.quote.ask_size <= 5
    assert 54500.0 + cap_res.quote.bid_size * cap_res.quote.bid_price <= aq.config.max_notional_exposure + 1e-6

    # Existing long inventory can still unwind even when portfolio notional is near max
    unwind_res = aq.adapt_quote(
        _ctx(regime=MarketRegime.NORMAL, inventory=60, other_notional=50000.0)
    )
    assert unwind_res.quote is not None
    assert unwind_res.quote.bid_size == 0
    assert unwind_res.quote.ask_size > 0

    # Inventory never exceeds spec.max_inventory
    inv_res = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, inventory=147))
    assert inv_res.quote is not None
    assert inv_res.quote.inventory + inv_res.quote.bid_size <= 150


def test_18_recovery_hysteresis_ramps_gradually_after_crash() -> None:
    cfg = AdaptiveQuoterConfig(recovery_hold_ticks=2, recovery_ramp_ticks=4)
    aq = AdaptiveQuoter(config=cfg)

    # Enter EXTREME_CRASH with inventory=20 -> RISK_REDUCTION
    c = aq.adapt_quote(_ctx(regime=MarketRegime.EXTREME_CRASH, seq=1, now_ms=1000, inventory=20))
    assert c.action == AdaptiveAction.RISK_REDUCTION
    assert c.recovery_progress == 0.0

    # Sudden flip to CALM on next tick does NOT jump back to full quoting
    r1 = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, seq=2, now_ms=1100, perceived_source_ts_ms=1090, inventory=0))
    assert r1.in_recovery is True
    assert r1.recovery_progress == 0.0

    # Collect subsequent recovery steps
    r2 = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, seq=3, now_ms=1200, perceived_source_ts_ms=1190, inventory=0))
    assert r2.in_recovery is True
    r3 = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, seq=4, now_ms=1300, perceived_source_ts_ms=1290, inventory=0))
    assert r3.in_recovery is True
    assert 0.0 < r3.recovery_progress < 1.0
    assert r3.spread_mult > cfg.calm_spread_mult

    # Continue healthy ticks until full recovery
    last = r3
    for k in range(5, 12):
        last = aq.adapt_quote(_ctx(regime=MarketRegime.CALM, seq=k, now_ms=1000 + k * 100, perceived_source_ts_ms=990 + k * 100, inventory=0))
    assert last.recovery_progress == 1.0
    assert last.in_recovery is False
    assert last.action == AdaptiveAction.COMPETITIVE


def test_19_repeated_deterministic_execution() -> None:
    q1 = AdaptiveQuoter()
    q2 = AdaptiveQuoter()
    seq_regimes = [
        MarketRegime.CALM,
        MarketRegime.NORMAL,
        MarketRegime.HIGH_VOLATILITY,
        MarketRegime.FLASH_CRASH,
        MarketRegime.CALM,
        MarketRegime.CALM,
    ]
    out1 = [q1.adapt_quote(_ctx(regime=r, seq=i + 1, now_ms=1000 + i * 100, perceived_source_ts_ms=990 + i * 100, inventory=10)) for i, r in enumerate(seq_regimes)]
    out2 = [q2.adapt_quote(_ctx(regime=r, seq=i + 1, now_ms=1000 + i * 100, perceived_source_ts_ms=990 + i * 100, inventory=10)) for i, r in enumerate(seq_regimes)]
    assert out1 == out2


def test_20_no_mutation_of_base_quote_or_strategy_config() -> None:
    base_quoter = AvellanedaStoikovQuoter()
    orig_gamma = base_quoter.gamma
    orig_kappa = base_quoter.kappa
    orig_horizon = base_quoter.horizon_years
    spec = _spec()
    base_q = base_quoter.compute_quote(
        spec=spec,
        seq=1,
        true_fair_value=100.0,
        perceived_fair_value=100.0,
        vol_annual=0.048,
        inventory=20,
        perceived_source_ts_ms=990,
        now_ms=1000,
    )
    snapshot_base_q = copy.deepcopy(base_q)
    snapshot_spec = copy.deepcopy(spec)

    aq = AdaptiveQuoter(base_quoter=base_quoter)
    res = aq.adapt_quote(_ctx(regime=MarketRegime.HIGH_VOLATILITY, spec=spec, inventory=20), base_quote=base_q)
    assert res.quote is not None
    assert base_q == snapshot_base_q
    assert spec == snapshot_spec
    assert base_quoter.gamma == orig_gamma
    assert base_quoter.kappa == orig_kappa
    assert base_quoter.horizon_years == orig_horizon
