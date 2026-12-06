from __future__ import annotations

import math

from app.config import load_quant_config
from app.crash_protection import (
    CrashAndInventoryProtector,
    CrashObservationInput,
    CrashProtectionConfig,
    DefensiveAction,
    OrderIntent,
)
from app.models import InstrumentSpec, Side


def _spec(
    *,
    symbol: str = "CORP-AAA-5Y",
    coupon_bps: int = 720,
    maturity_years: float = 5.0,
    max_inventory: int = 150,
    base_vol: float = 0.048,
) -> InstrumentSpec:
    return InstrumentSpec(
        symbol=symbol,
        name=f"Bond {symbol}",
        sector="CORP",
        coupon_bps=coupon_bps,
        maturity_years=maturity_years,
        tick_size=0.01,
        lot_size=10,
        max_inventory=max_inventory,
        ref_price=100.0,
        base_vol_annual=base_vol,
    )


def _obs(
    *,
    spec: InstrumentSpec | None = None,
    seq: int = 1,
    now_ms: int = 1000,
    mid_price: float = 100.0,
    vol_annual: float = 0.048,
    inventory: int = 0,
    market_data_age_ms: float = 10.0,
    source_ts_ms: int | None = None,
    spread_bps: float | None = 6.0,
    book_depth: float | None = 100.0,
    imbalance: float = 0.0,
) -> CrashObservationInput:
    sp = spec or _spec()
    return CrashObservationInput(
        spec=sp,
        seq=seq,
        now_ms=now_ms,
        mid_price=mid_price,
        vol_annual=vol_annual,
        inventory=inventory,
        market_data_age_ms=market_data_age_ms,
        source_ts_ms=source_ts_ms if source_ts_ms is not None else now_ms - int(market_data_age_ms),
        spread_bps=spread_bps,
        book_depth=book_depth,
        imbalance=imbalance,
    )


def test_flash_crash_and_extreme_crash_detection() -> None:
    p = CrashAndInventoryProtector()
    sp = _spec()
    for i in range(4):
        d0 = p.observe_symbol(_obs(spec=sp, seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0))
        assert d0.action == DefensiveAction.NORMAL

    # Persistent multi-tick flash crash (-150 bps then -130 bps) + thin book + high vol accel + long wrong-way inv
    p.observe_symbol(
        _obs(
            spec=sp,
            seq=5,
            now_ms=1400,
            mid_price=98.50,
            vol_annual=0.11,
            inventory=75,
            spread_bps=14.0,
            book_depth=50.0,
            imbalance=-0.70,
        )
    )
    flash = p.observe_symbol(
        _obs(
            spec=sp,
            seq=6,
            now_ms=1500,
            mid_price=97.20,
            vol_annual=0.13,
            inventory=90,
            spread_bps=17.0,
            book_depth=40.0,
            imbalance=-0.82,
        )
    )
    assert flash.action == DefensiveAction.RISK_REDUCTION_ONLY
    assert flash.allow_risk_increasing is False
    assert flash.allow_risk_reducing is True
    assert flash.diagnostics.wrong_way_exposure is True

    # Escalate into extreme crash cascade (-10% = -1,000 bps) -> EMERGENCY_HALT
    extreme = p.observe_symbol(
        _obs(
            spec=sp,
            seq=7,
            now_ms=1600,
            mid_price=89.50,
            vol_annual=0.20,
            inventory=90,
            spread_bps=28.0,
            book_depth=15.0,
            imbalance=-0.95,
        )
    )
    assert extreme.action == DefensiveAction.EMERGENCY_HALT
    assert extreme.allow_risk_increasing is False


def test_temporary_jump_vs_persistent_crash() -> None:
    p = CrashAndInventoryProtector()
    sp = _spec()
    for i in range(4):
        p.observe_symbol(_obs(spec=sp, seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0))

    # Isolated temporary jump (+85 bps) that partially reverts (-30 bps) without liquidity collapse
    j1 = p.observe_symbol(
        _obs(
            spec=sp,
            seq=5,
            now_ms=1400,
            mid_price=100.85,
            vol_annual=0.075,
            spread_bps=8.5,
            book_depth=85.0,
            imbalance=0.35,
        )
    )
    assert j1.diagnostics.is_temporary_jump is True
    assert j1.action == DefensiveAction.REDUCE_QUOTE_SIZE

    j2 = p.observe_symbol(
        _obs(
            spec=sp,
            seq=6,
            now_ms=1500,
            mid_price=100.50,
            vol_annual=0.068,
            spread_bps=7.0,
            book_depth=92.0,
            imbalance=0.10,
        )
    )
    assert j2.action in (DefensiveAction.REDUCE_QUOTE_SIZE, DefensiveAction.WIDEN_QUOTES)
    assert j2.allow_risk_increasing is True


def test_liquidity_disappearance_and_spread_expansion_protection() -> None:
    p = CrashAndInventoryProtector()
    sp = _spec()
    # Liquidity dries up (depth drops 75%, spread expands > 3x) with elevated vol
    d = p.observe_symbol(
        _obs(
            spec=sp,
            seq=1,
            now_ms=1000,
            mid_price=99.90,
            vol_annual=0.088,
            inventory=60,
            spread_bps=22.0,
            book_depth=22.0,
        )
    )
    assert d.action == DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES
    assert d.allow_risk_increasing is False
    assert d.allow_risk_reducing is True
    assert d.diagnostics.liquidity_stress_score >= 0.65


def test_single_instrument_vs_systemic_portfolio_stress() -> None:
    cfg = load_quant_config()
    p = CrashAndInventoryProtector()
    syms = list(cfg.instruments.keys())

    # Warm up all 6 instruments
    for step in range(4):
        now = 1000 + step * 100
        for sym in syms:
            p.observe_symbol(_obs(spec=cfg.instruments[sym], seq=step + 1, now_ms=now, mid_price=cfg.instruments[sym].ref_price, vol_annual=cfg.instruments[sym].base_vol_annual))

    # Crash ONLY GOVT-2Y (low DV01 share); keep other 5 calm
    s2y = cfg.instruments["GOVT-2Y"]
    p.observe_symbol(_obs(spec=s2y, seq=5, now_ms=1400, mid_price=s2y.ref_price * 0.984, vol_annual=0.09, inventory=10, spread_bps=16.0, book_depth=35.0, imbalance=-0.8))
    p.observe_symbol(_obs(spec=s2y, seq=6, now_ms=1500, mid_price=s2y.ref_price * 0.970, vol_annual=0.11, inventory=10, spread_bps=20.0, book_depth=30.0, imbalance=-0.85))
    for sym in syms:
        if sym != "GOVT-2Y":
            sp = cfg.instruments[sym]
            p.observe_symbol(_obs(spec=sp, seq=6, now_ms=1500, mid_price=sp.ref_price, vol_annual=sp.base_vol_annual))

    port_isolated = p.evaluate_portfolio(seq=6, now_ms=1500)
    assert port_isolated.systemic_crash_active is False
    assert port_isolated.crashing_symbols == ("GOVT-2Y",)
    assert port_isolated.portfolio_action in (DefensiveAction.NORMAL, DefensiveAction.WIDEN_QUOTES)

    # Now crash a second instrument (CORP-AAA-5Y) -> triggers systemic crash protection
    sc = cfg.instruments["CORP-AAA-5Y"]
    p.observe_symbol(_obs(spec=sc, seq=7, now_ms=1600, mid_price=sc.ref_price * 0.980, vol_annual=0.12, inventory=40, spread_bps=16.0, book_depth=35.0, imbalance=-0.8))
    p.observe_symbol(_obs(spec=sc, seq=8, now_ms=1700, mid_price=sc.ref_price * 0.968, vol_annual=0.14, inventory=50, spread_bps=22.0, book_depth=25.0, imbalance=-0.9))
    port_sys = p.evaluate_portfolio(seq=8, now_ms=1700)
    assert port_sys.systemic_crash_active is True
    assert len(port_sys.crashing_symbols) >= 2
    assert port_sys.portfolio_action == DefensiveAction.RISK_REDUCTION_ONLY


def test_long_short_inventory_and_dv01_concentration_across_tenors() -> None:
    cfg = load_quant_config()
    p = CrashAndInventoryProtector()

    # 80 units of short-duration GOVT-2Y (~1.5 DV01) vs 80 units of INFRA-15Y (~8+ DV01)
    s2y = cfg.instruments["GOVT-2Y"]
    s15y = cfg.instruments["INFRA-15Y"]
    d_2y = p.observe_symbol(_obs(spec=s2y, seq=1, now_ms=1000, mid_price=100.0, vol_annual=s2y.base_vol_annual, inventory=80))
    d_15y = p.observe_symbol(_obs(spec=s15y, seq=1, now_ms=1000, mid_price=100.0, vol_annual=s15y.base_vol_annual, inventory=-80))

    assert d_15y.diagnostics.abs_dv01 > d_2y.diagnostics.abs_dv01 * 4.0
    assert d_15y.action == DefensiveAction.WITHDRAW_RISK_INCREASING_QUOTES
    assert d_2y.action == DefensiveAction.NORMAL

    # Portfolio sees heavy gross DV01 and HHI concentration on INFRA-15Y
    port = p.evaluate_portfolio(seq=1, now_ms=1000)
    assert port.dominant_dv01_symbol == "INFRA-15Y"
    assert port.max_symbol_dv01_share >= 0.80
    assert port.dv01_hhi >= 0.70


def test_risk_reducing_vs_risk_increasing_order_gate() -> None:
    p = CrashAndInventoryProtector()
    sp = _spec(max_inventory=150)

    # Put CORP-AAA-5Y into RISK_REDUCTION_ONLY while LONG +60 units
    for i in range(3):
        p.observe_symbol(_obs(spec=sp, seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0, inventory=60))
    p.observe_symbol(_obs(spec=sp, seq=4, now_ms=1300, mid_price=98.40, vol_annual=0.11, inventory=60, spread_bps=16.0, book_depth=45.0, imbalance=-0.8))
    dec = p.observe_symbol(_obs(spec=sp, seq=5, now_ms=1400, mid_price=97.00, vol_annual=0.13, inventory=60, spread_bps=20.0, book_depth=35.0, imbalance=-0.85))
    assert dec.action == DefensiveAction.RISK_REDUCTION_ONLY

    # BUY (risk-increasing) must be rejected
    buy_inc = p.evaluate_proposed_order(
        OrderIntent(symbol="CORP-AAA-5Y", side=Side.BUY, quantity=10, price=97.0),
        current_inventory=60,
        spec=sp,
    )
    assert buy_inc.allowed is False
    assert buy_inc.is_risk_increasing is True

    # SELL 25 (risk-reducing from +60 -> +35) must be preserved
    sell_red = p.evaluate_proposed_order(
        OrderIntent(symbol="CORP-AAA-5Y", side=Side.SELL, quantity=25, price=97.0),
        current_inventory=60,
        spec=sp,
    )
    assert sell_red.allowed is True
    assert sell_red.is_risk_reducing is True
    assert sell_red.approved_qty == 25
    assert sell_red.post_inventory == 35

    # Normal market hard limits still block max_inventory, max_notional, and drawdown
    p_norm = CrashAndInventoryProtector()
    inv_breach = p_norm.evaluate_proposed_order(
        OrderIntent(symbol="CORP-AAA-5Y", side=Side.BUY, quantity=10, price=100.0),
        current_inventory=145,
        spec=sp,
    )
    assert inv_breach.allowed is False
    assert inv_breach.reason_code == "MAX_INVENTORY_BREACH"

    notional_breach = p_norm.evaluate_proposed_order(
        OrderIntent(symbol="CORP-AAA-5Y", side=Side.BUY, quantity=10, price=100.0),
        current_inventory=10,
        spec=sp,
        other_symbols_gross_notional=53_500.0,
    )
    assert notional_breach.allowed is False
    assert notional_breach.reason_code == "MAX_NOTIONAL_BREACH"

    dd_breach = p_norm.evaluate_proposed_order(
        OrderIntent(symbol="CORP-AAA-5Y", side=Side.BUY, quantity=10, price=100.0),
        current_inventory=0,
        spec=sp,
        current_drawdown_pct=0.15,
    )
    assert dd_breach.allowed is False
    assert dd_breach.reason_code == "KILL_SWITCH_OR_DRAWDOWN_LOCK"


def test_stale_delayed_nonfinite_telemetry_fail_closed() -> None:
    p = CrashAndInventoryProtector()
    sp = _spec()
    # Non-finite price -> EMERGENCY_HALT
    d_nan = p.observe_symbol(_obs(spec=sp, seq=1, now_ms=1000, mid_price=float("nan"), inventory=20))
    assert d_nan.action == DefensiveAction.EMERGENCY_HALT
    assert d_nan.diagnostics.freshness_ok is False
    assert d_nan.allow_risk_reducing is False

    # Stale > 500ms -> EMERGENCY_HALT
    p2 = CrashAndInventoryProtector()
    d_stale = p2.observe_symbol(_obs(spec=sp, seq=1, now_ms=2000, market_data_age_ms=600.0, inventory=20))
    assert d_stale.action == DefensiveAction.EMERGENCY_HALT
    verdict = p2.evaluate_proposed_order(
        OrderIntent(symbol="CORP-AAA-5Y", side=Side.SELL, quantity=10, price=100.0),
        current_inventory=20,
        spec=sp,
    )
    assert verdict.allowed is False
    assert verdict.reason_code == "STALE_OR_CORRUPT_TELEMETRY_BLOCK"


def test_recovery_hysteresis_min_dwell_and_deterministic_replay() -> None:
    def _run_trace() -> list[DefensiveAction]:
        cfg = CrashProtectionConfig(
            min_dwell_risk_reduction=4,
            min_dwell_reduce_size=2,
            crash_recovery_confirm_ticks=4,
            stabilize_confirm_ticks=2,
        )
        p = CrashAndInventoryProtector(cfg)
        sp = _spec()
        actions: list[DefensiveAction] = []

        for i in range(3):
            actions.append(p.observe_symbol(_obs(spec=sp, seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0)).action)
        # Crash
        actions.append(p.observe_symbol(_obs(spec=sp, seq=4, now_ms=1300, mid_price=98.3, vol_annual=0.12, inventory=50, spread_bps=16.0, book_depth=45.0, imbalance=-0.8)).action)
        actions.append(p.observe_symbol(_obs(spec=sp, seq=5, now_ms=1400, mid_price=96.9, vol_annual=0.14, inventory=50, spread_bps=21.0, book_depth=35.0, imbalance=-0.9)).action)

        # Immediate healthy tick must NOT revert straight to NORMAL
        actions.append(p.observe_symbol(_obs(spec=sp, seq=6, now_ms=1500, mid_price=97.0, vol_annual=0.048, inventory=0, spread_bps=6.0, book_depth=100.0)).action)
        # Continue stabilized healthy ticks until stepped recovery back to NORMAL (window expires old peak move after 20 ticks)
        for k in range(7, 36):
            actions.append(p.observe_symbol(_obs(spec=sp, seq=k, now_ms=1000 + k * 100, mid_price=97.0, vol_annual=0.048, inventory=0, spread_bps=6.0, book_depth=100.0)).action)
        return actions

    trace1 = _run_trace()
    trace2 = _run_trace()
    assert trace1 == trace2  # Deterministic replay
    assert trace1[4] == DefensiveAction.RISK_REDUCTION_ONLY
    # Tick right after crash remains in RISK_REDUCTION_ONLY (no immediate snap back)
    assert trace1[5] == DefensiveAction.RISK_REDUCTION_ONLY
    # Steps down gracefully through intermediate state to NORMAL once stabilized & window clears
    assert DefensiveAction.REDUCE_QUOTE_SIZE in trace1[6:]
    assert trace1[-1] == DefensiveAction.NORMAL
