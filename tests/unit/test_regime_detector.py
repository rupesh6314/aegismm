from __future__ import annotations

import copy
import math
from typing import List

from app.regime_detector import (
    MarketRegime,
    MarketRegimeDetector,
    RegimeDecision,
    RegimeObservation,
    RegimeThresholds,
)


def _obs(
    *,
    symbol: str = "CORP-AAA-5Y",
    seq: int = 1,
    now_ms: int = 1_000,
    mid_price: float = 100.0,
    vol_annual: float = 0.045,
    base_vol_annual: float = 0.045,
    market_data_age_ms: float = 10.0,
    imbalance: float = 0.0,
    spread_bps: float | None = 6.0,
    baseline_spread_bps: float = 6.0,
    book_depth: float | None = 100.0,
    baseline_book_depth: float = 100.0,
    update_freq_hz: float | None = 10.0,
    markout_100_bps: float | None = 1.5,
    markout_500_bps: float | None = 2.0,
    markout_1000_bps: float | None = 2.0,
    toxic_fill_rate: float | None = 0.10,
    settled_toxic_samples: int = 10,
    overdue_unsettled_count: int = 0,
    recent_fill_count: int = 2,
    recent_same_side_fills: int = 0,
    inventory: int = 5,
    max_inventory: int = 150,
    abs_dv01: float = 0.5,
    dv01_budget: float = 5.0,
    momentum_bps: float = 0.0,
) -> RegimeObservation:
    return RegimeObservation(
        symbol=symbol,
        seq=seq,
        now_ms=now_ms,
        mid_price=mid_price,
        vol_annual=vol_annual,
        base_vol_annual=base_vol_annual,
        market_data_age_ms=market_data_age_ms,
        imbalance=imbalance,
        spread_bps=spread_bps,
        baseline_spread_bps=baseline_spread_bps,
        book_depth=book_depth,
        baseline_book_depth=baseline_book_depth,
        update_freq_hz=update_freq_hz,
        markout_100_bps=markout_100_bps,
        markout_500_bps=markout_500_bps,
        markout_1000_bps=markout_1000_bps,
        toxic_fill_rate=toxic_fill_rate,
        settled_toxic_samples=settled_toxic_samples,
        overdue_unsettled_count=overdue_unsettled_count,
        recent_fill_count=recent_fill_count,
        recent_same_side_fills=recent_same_side_fills,
        inventory=inventory,
        max_inventory=max_inventory,
        abs_dv01=abs_dv01,
        dv01_budget=dv01_budget,
        momentum_bps=momentum_bps,
    )


def test_detects_calm_and_normal_regimes() -> None:
    detector = MarketRegimeDetector()
    decisions: List[RegimeDecision] = []
    # Calm stream: low vol, tight spread, deep book, fresh telemetry
    for i in range(6):
        px = 100.0 + (0.002 if i % 2 == 0 else -0.002)
        decisions.append(
            detector.observe(
                _obs(
                    seq=i + 1,
                    now_ms=1000 + i * 100,
                    mid_price=px,
                    vol_annual=0.044,
                    spread_bps=5.8,
                    book_depth=105.0,
                )
            )
        )
    assert decisions[-1].regime == MarketRegime.CALM
    assert decisions[-1].confidence >= 0.70

    # Mild normal activity: slightly elevated vol & modest flow imbalance, not stressed
    norm_decisions: List[RegimeDecision] = []
    for i in range(6, 12):
        px = 100.0 + (0.015 if i % 2 == 0 else -0.015)
        norm_decisions.append(
            detector.observe(
                _obs(
                    seq=i + 1,
                    now_ms=1000 + i * 100,
                    mid_price=px,
                    vol_annual=0.062,  # 1.38x baseline (above calm max 1.15, below high vol 1.65)
                    spread_bps=7.2,
                    book_depth=85.0,
                    imbalance=0.25,
                    toxic_fill_rate=0.18,
                    markout_500_bps=0.4,
                    inventory=60,
                )
            )
        )
    assert norm_decisions[-1].regime == MarketRegime.NORMAL


def test_detects_high_volatility_from_vol_and_realized_moves() -> None:
    detector = MarketRegimeDetector()
    for i in range(3):
        detector.observe(_obs(seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0))

    last = None
    mids = [100.08, 99.96, 100.10, 99.95, 100.11]
    for j, mid in enumerate(mids):
        last = detector.observe(
            _obs(
                seq=4 + j,
                now_ms=1300 + j * 100,
                mid_price=mid,
                vol_annual=0.125,  # 2.78x base
                spread_bps=9.2,
                book_depth=80.0,
            )
        )
    assert last is not None
    assert last.regime == MarketRegime.HIGH_VOLATILITY
    assert last.features.effective_vol_ratio >= 2.2
    assert last.features.vol_acceleration >= 1.15


def test_detects_price_jump_regime() -> None:
    detector = MarketRegimeDetector()
    for i in range(4):
        detector.observe(_obs(seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0))

    # Sharp single-tick jump (+90 bps = high z-score, vol acceleration) without sustained multi-shock crash
    d = detector.observe(
        _obs(
            seq=5,
            now_ms=1400,
            mid_price=100.90,
            vol_annual=0.075,
            spread_bps=9.0,
            imbalance=0.55,
        )
    )
    assert d.regime == MarketRegime.PRICE_JUMP
    assert d.features.return_zscore >= 10.0


def test_detects_predator_flow_then_escalates_to_toxic_flow() -> None:
    detector = MarketRegimeDetector()
    # Pre-settlement predator pressure: strong imbalance, moderate lag, fast +100ms markout adverse, clustering
    pred_decision = None
    for i in range(4):
        pred_decision = detector.observe(
            _obs(
                seq=i + 1,
                now_ms=1000 + i * 100,
                mid_price=100.0 + i * 0.02,
                vol_annual=0.055,
                market_data_age_ms=170.0,
                imbalance=0.78,
                markout_100_bps=-2.1,
                markout_500_bps=None,
                markout_1000_bps=None,
                toxic_fill_rate=None,
                settled_toxic_samples=0,
                recent_same_side_fills=4,
                momentum_bps=18.0,
            )
        )
    assert pred_decision is not None
    assert pred_decision.regime == MarketRegime.PREDATOR_FLOW

    # Later ticks: settled adverse 500ms/1000ms markouts & high toxic_fill_rate -> TOXIC_FLOW
    tox_decision = None
    for i in range(4, 10):
        tox_decision = detector.observe(
            _obs(
                seq=i + 1,
                now_ms=1000 + i * 100,
                mid_price=100.06 + (i - 4) * 0.01,
                vol_annual=0.055,
                market_data_age_ms=40.0,
                imbalance=0.60,
                markout_100_bps=-2.0,
                markout_500_bps=-4.2,
                markout_1000_bps=-4.8,
                toxic_fill_rate=0.52,
                settled_toxic_samples=12,
                recent_same_side_fills=3,
            )
        )
    assert tox_decision is not None
    assert tox_decision.regime == MarketRegime.TOXIC_FLOW


def test_detects_liquidity_stress() -> None:
    detector = MarketRegimeDetector()
    decision = None
    for i in range(4):
        decision = detector.observe(
            _obs(
                seq=i + 1,
                now_ms=1000 + i * 100,
                mid_price=100.0,
                vol_annual=0.055,
                spread_bps=19.5,  # 3.25x baseline 6.0
                book_depth=25.0,  # 0.25x baseline 100.0
                imbalance=0.50,
            )
        )
    assert decision is not None
    assert decision.regime == MarketRegime.LIQUIDITY_STRESS


def test_detects_flash_crash_and_extreme_crash() -> None:
    detector = MarketRegimeDetector()
    for i in range(3):
        detector.observe(_obs(seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0))

    # Flash crash: ~2.6% drop over 2 ticks with vol surge & imbalance
    detector.observe(
        _obs(
            seq=4,
            now_ms=1300,
            mid_price=98.40,
            vol_annual=0.11,
            imbalance=-0.75,
            book_depth=55.0,
            inventory=90,
        )
    )
    flash_d = detector.observe(
        _obs(
            seq=5,
            now_ms=1400,
            mid_price=97.30,
            vol_annual=0.125,
            imbalance=-0.82,
            book_depth=45.0,
            inventory=115,
            abs_dv01=4.2,
        )
    )
    assert flash_d.regime == MarketRegime.FLASH_CRASH

    # Extreme crash escalation: 10% drop cascade with severe illiquidity & adverse markout
    ext_d = detector.observe(
        _obs(
            seq=6,
            now_ms=1500,
            mid_price=90.00,
            vol_annual=0.18,
            imbalance=-0.95,
            spread_bps=24.0,
            book_depth=18.0,
            markout_500_bps=-8.5,
            inventory=140,
            abs_dv01=4.8,
        )
    )
    assert ext_d.regime == MarketRegime.EXTREME_CRASH


def test_detects_data_stale_from_age_frequency_and_non_finite() -> None:
    detector = MarketRegimeDetector()
    # High latency age > 550ms
    d_age = detector.observe(
        _obs(seq=1, now_ms=1000, market_data_age_ms=610.0, update_freq_hz=10.0)
    )
    assert d_age.regime == MarketRegime.DATA_STALE

    # Fresh recovery requires confirm ticks + min duration
    detector2 = MarketRegimeDetector()
    d_nan = detector2.observe(_obs(seq=1, now_ms=1000, mid_price=float("nan")))
    assert d_nan.regime == MarketRegime.DATA_STALE
    assert math.isfinite(d_nan.confidence)

    # Dropped feed frequency combined with moderate stale age warning
    detector3 = MarketRegimeDetector()
    d3 = None
    for i in range(3):
        d3 = detector3.observe(
            _obs(
                seq=i + 1,
                now_ms=1000 + i * 1000,
                market_data_age_ms=410.0,
                update_freq_hz=1.2,
            )
        )
    assert d3 is not None
    assert d3.regime == MarketRegime.DATA_STALE


def test_hysteresis_and_min_duration_prevent_chatter() -> None:
    th = RegimeThresholds(
        min_duration_high_vol=4,
        exit_confirm_ticks=3,
        enter_confirm_ticks=2,
    )
    detector = MarketRegimeDetector(th)

    # Establish CALM baseline
    for i in range(6):
        detector.observe(_obs(seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0))
    assert detector.get_symbol_decision("CORP-AAA-5Y") is not None
    assert detector.get_symbol_decision("CORP-AAA-5Y").regime == MarketRegime.CALM  # type: ignore[union-attr]

    # Single-tick mild vol blip must NOT switch CALM out (anti-chatter)
    d_blip = detector.observe(
        _obs(
            seq=7,
            now_ms=1600,
            mid_price=100.06,
            vol_annual=0.088,  # 1.95x
            spread_bps=9.5,
        )
    )
    assert d_blip.regime == MarketRegime.CALM

    # Sustained high volatility transitions into HIGH_VOLATILITY
    d_hv = None
    for j in range(4):
        d_hv = detector.observe(
            _obs(
                seq=8 + j,
                now_ms=1700 + j * 100,
                mid_price=100.0 + (0.09 if j % 2 == 0 else -0.09),
                vol_annual=0.13,
                spread_bps=10.5,
            )
        )
    assert d_hv is not None
    assert d_hv.regime == MarketRegime.HIGH_VOLATILITY

    # First calm tick after entering HIGH_VOLATILITY stays locked due to min_duration + cooldown
    d_reentry = detector.observe(
        _obs(seq=12, now_ms=2100, mid_price=100.0, vol_annual=0.045, spread_bps=6.0, book_depth=100.0)
    )
    assert d_reentry.regime == MarketRegime.HIGH_VOLATILITY

    # Wait out rolling vol decay + min duration + exit confirm -> returns gracefully to NORMAL / CALM
    d_rec = d_reentry
    for k in range(13, 32):
        d_rec = detector.observe(
            _obs(seq=k, now_ms=1000 + k * 100, mid_price=100.0, vol_annual=0.045, spread_bps=6.0, book_depth=100.0)
        )
    assert d_rec.regime in (MarketRegime.NORMAL, MarketRegime.CALM)


def test_causal_no_lookahead_and_missing_telemetry_safety() -> None:
    prefix = [
        _obs(seq=i + 1, now_ms=1000 + i * 100, mid_price=100.0 + i * 0.005, vol_annual=0.05)
        for i in range(6)
    ]
    calm_future = copy.deepcopy(prefix) + [
        _obs(seq=7, now_ms=1600, mid_price=100.03, vol_annual=0.045)
    ]
    crash_future = copy.deepcopy(prefix) + [
        _obs(seq=7, now_ms=1600, mid_price=88.0, vol_annual=0.22, imbalance=-0.95)
    ]

    d1 = MarketRegimeDetector()
    d2 = MarketRegimeDetector()
    out1 = [d1.observe(o) for o in calm_future]
    out2 = [d2.observe(o) for o in crash_future]
    assert out1[5] == out2[5]

    # Missing microstructure telemetry must NOT auto-promote to CALM
    d_miss = MarketRegimeDetector()
    res = None
    for i in range(8):
        res = d_miss.observe(
            _obs(
                seq=i + 1,
                now_ms=1000 + i * 100,
                mid_price=100.0,
                vol_annual=0.044,
                spread_bps=None,
                book_depth=None,
            )
        )
    assert res is not None
    assert res.features.telemetry_missing is True
    assert res.regime != MarketRegime.CALM


def test_per_symbol_isolation_and_portfolio_regime_aggregation() -> None:
    detector = MarketRegimeDetector()
    calm_syms = ["GOVT-2Y", "NBFC-AA-3Y", "PSU-AAA-7Y", "GOVT-10Y", "INFRA-15Y"]
    for step in range(6):
        now = 1000 + step * 100
        for sym in calm_syms:
            detector.observe(_obs(symbol=sym, seq=step + 1, now_ms=now, mid_price=100.0, vol_annual=0.045))
        # Isolate only CORP-AAA-5Y into DATA_STALE
        detector.observe(
            _obs(
                symbol="CORP-AAA-5Y",
                seq=step + 1,
                now_ms=now,
                mid_price=100.0,
                market_data_age_ms=650.0,
            )
        )

    corp = detector.get_symbol_decision("CORP-AAA-5Y")
    govt2 = detector.get_symbol_decision("GOVT-2Y")
    assert corp is not None and corp.regime == MarketRegime.DATA_STALE
    assert govt2 is not None and govt2.regime == MarketRegime.CALM

    # Isolated 1/6 DATA_STALE does not falsely declare whole portfolio DATA_STALE
    port1 = detector.evaluate_portfolio(seq=6, now_ms=1500, portfolio_dv01=3.0, portfolio_dv01_limit=25.0)
    assert port1.stale_symbol_count == 1
    assert port1.regime != MarketRegime.DATA_STALE

    # Heavy portfolio DV01 utilization overrides CALM -> NORMAL
    port_heavy = detector.evaluate_portfolio(seq=6, now_ms=1500, portfolio_dv01=19.0, portfolio_dv01_limit=25.0)
    assert port_heavy.regime == MarketRegime.NORMAL

    # Multi-bond flash crash escalates portfolio regime cleanly
    for sym in ("GOVT-2Y", "CORP-AAA-5Y", "GOVT-10Y"):
        detector.observe(
            _obs(
                symbol=sym,
                seq=7,
                now_ms=1600,
                mid_price=97.10,
                vol_annual=0.14,
                imbalance=-0.88,
                book_depth=35.0,
                abs_dv01=4.5,
            )
        )
    port_crash = detector.evaluate_portfolio(seq=7, now_ms=1600, portfolio_dv01=16.0, portfolio_dv01_limit=25.0)
    assert port_crash.regime == MarketRegime.FLASH_CRASH
    assert port_crash.critical_symbol_count >= 3
