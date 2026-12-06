from __future__ import annotations

import copy
import math

from app.bond_analytics import compute_bond_risk_metrics
from app.config import load_quant_config
from app.models import Side
from app.toxicity import (
    AdvancedToxicityAnalyzer,
    FillContextObservation,
    LossClassification,
    MarketContextObservation,
    RecommendedToxicityAction,
    ToxicityAnalyzerConfig,
    ToxicityTelemetryStatus,
)


def _fill(
    *,
    tid: str,
    seq: int,
    symbol: str = "CORP-AAA-5Y",
    side: Side = Side.BUY,
    fill_price: float = 100.0,
    quantity: int = 10,
    ts_ms: int = 10_000,
    baseline_mids: dict[str, float] | None = None,
    vol_annual: float = 0.048,
    base_vol_annual: float = 0.048,
    imbalance: float = 0.0,
    spread_bps: float = 6.0,
    book_depth: float = 100.0,
    quote_age_ms: float = 15.0,
    momentum_bps: float = 0.0,
) -> FillContextObservation:
    base = baseline_mids if baseline_mids is not None else {symbol: 100.0, "GOVT-10Y": 100.0, "PSU-AAA-7Y": 100.0}
    return FillContextObservation(
        trade_id=tid,
        seq=seq,
        symbol=symbol,
        side=side,
        fill_price=fill_price,
        quantity=quantity,
        fill_ts_ms=ts_ms,
        baseline_mids=base,
        vol_annual=vol_annual,
        base_vol_annual=base_vol_annual,
        imbalance=imbalance,
        spread_bps=spread_bps,
        book_depth=book_depth,
        quote_age_ms=quote_age_ms,
        momentum_bps=momentum_bps,
    )


def test_random_noise_and_transient_bounce_not_marked_toxic() -> None:
    cfg = load_quant_config()
    analyzer = AdvancedToxicityAnalyzer(instruments=cfg.instruments)
    base = {"CORP-AAA-5Y": 100.0, "GOVT-10Y": 100.0, "PSU-AAA-7Y": 100.0}

    t = 10_000
    for i in range(10):
        # Transient small -1.8 bps bounce at 500ms that mean-reverts back at 1000ms
        analyzer.register_fill(
            _fill(tid=f"noise-{i}", seq=i + 1, ts_ms=t, baseline_mids=base, imbalance=0.05 if i % 2 == 0 else -0.05)
        )
        analyzer.advance_with_tick(now_ms=t + 100, mid_prices={**base, "CORP-AAA-5Y": 99.995})
        analyzer.advance_with_tick(now_ms=t + 500, mid_prices={**base, "CORP-AAA-5Y": 99.982})
        analyzer.advance_with_tick(now_ms=t + 1000, mid_prices={**base, "CORP-AAA-5Y": 100.005})
        t += 1200

    res = analyzer.analyze_symbol("CORP-AAA-5Y", now_ms=t)
    assert res.classification == LossClassification.RANDOM_NOISE
    assert res.telemetry_status == ToxicityTelemetryStatus.HEALTHY
    assert res.recommended_action == RecommendedToxicityAction.NONE
    assert res.evidence.adverse_selection_count == 0


def test_predator_flow_detected_without_counterparty_labels() -> None:
    cfg = load_quant_config()
    analyzer = AdvancedToxicityAnalyzer(instruments=cfg.instruments)
    base = {"CORP-AAA-5Y": 100.0, "GOVT-10Y": 100.0, "PSU-AAA-7Y": 100.0}

    # Clustered BUY fills on lagged quotes with sell-side book imbalance and worsening markouts
    t = 20_000
    for i in range(10):
        analyzer.register_fill(
            _fill(
                tid=f"pred-{i}",
                seq=i + 1,
                side=Side.BUY,
                ts_ms=t,
                baseline_mids=base,
                imbalance=-0.72,
                spread_bps=12.0,
                book_depth=45.0,
                quote_age_ms=160.0,
                momentum_bps=-14.0,
            )
        )
        analyzer.advance_with_tick(now_ms=t + 100, mid_prices={**base, "CORP-AAA-5Y": 99.985})
        analyzer.advance_with_tick(now_ms=t + 500, mid_prices={**base, "CORP-AAA-5Y": 99.950})
        analyzer.advance_with_tick(now_ms=t + 1000, mid_prices={**base, "CORP-AAA-5Y": 99.930})
        t += 300

    res = analyzer.analyze_symbol("CORP-AAA-5Y", now_ms=t + 1000)
    assert res.classification == LossClassification.GENUINE_ADVERSE_SELECTION
    assert res.toxicity_score >= 0.65
    assert res.evidence.toxic_fill_rate == 1.0
    assert res.recommended_action in (
        RecommendedToxicityAction.SELECTIVE_THROTTLE,
        RecommendedToxicityAction.PAUSE_OR_UNWIND,
    )
    assert res.suggested_bid_size_mult < res.suggested_ask_size_mult
    assert res.suggested_spread_mult >= 1.8


def test_normal_losing_macro_mtm_and_volatility_driven_losses_distinguished() -> None:
    cfg = load_quant_config()

    # 1. Parallel yield-curve shift across different DV01 bonds -> NORMAL_INVENTORY_MTM
    analyzer_mtm = AdvancedToxicityAnalyzer(instruments=cfg.instruments)
    base_mids = {sym: spec.ref_price for sym, spec in cfg.instruments.items()}
    shocked = {}
    for sym, spec in cfg.instruments.items():
        m = compute_bond_risk_metrics(spec, spec.ref_price, 0)
        shocked[sym] = round(spec.ref_price * (1.0 - m.modified_duration * 0.0010), 4)

    t = 30_000
    for i in range(8):
        # Test both short-duration 2Y and long-duration 15Y against peer curve
        for sym in ("GOVT-2Y", "INFRA-15Y"):
            analyzer_mtm.register_fill(
                _fill(
                    tid=f"mtm-{sym}-{i}",
                    seq=i * 2 + (1 if sym == "GOVT-2Y" else 2),
                    symbol=sym,
                    side=Side.BUY,
                    fill_price=base_mids[sym],
                    ts_ms=t,
                    baseline_mids=base_mids,
                )
            )
        analyzer_mtm.advance_with_tick(now_ms=t + 500, mid_prices=shocked)
        analyzer_mtm.advance_with_tick(now_ms=t + 1000, mid_prices=shocked)
        t += 1200

    res_2y = analyzer_mtm.analyze_symbol("GOVT-2Y", now_ms=t)
    res_15y = analyzer_mtm.analyze_symbol("INFRA-15Y", now_ms=t)
    assert res_2y.classification == LossClassification.NORMAL_INVENTORY_MTM
    assert res_15y.classification == LossClassification.NORMAL_INVENTORY_MTM
    assert res_2y.recommended_action == RecommendedToxicityAction.NONE
    assert res_15y.recommended_action == RecommendedToxicityAction.NONE

    # 2. High-volatility noise fills (-2.6 bps move when 500ms sigma is ~3.6 bps -> |z| < 1.25, spaced out, unbiased)
    analyzer_vol = AdvancedToxicityAnalyzer(instruments=cfg.instruments)
    t_v = 40_000
    for i in range(10):
        side = Side.BUY if i % 2 == 0 else Side.SELL
        # Slightly elevated vol (0.16 = 3.3x base 0.048 -> 500ms sigma ~ 3.61 bps), well spaced (>1500ms)
        analyzer_vol.register_fill(
            _fill(
                tid=f"vol-{i}",
                seq=i + 1,
                symbol="CORP-AAA-5Y",
                side=side,
                fill_price=100.0,
                ts_ms=t_v,
                baseline_mids=base_mids,
                vol_annual=0.16,
                base_vol_annual=0.048,
                imbalance=0.05,
                quote_age_ms=10.0,
            )
        )
        # Move -2.6 bps against side -> raw markout = -2.6 bps (< -1.5 naive threshold!) but z ~ -0.72 sigma
        mid_adv = 99.974 if side == Side.BUY else 100.026
        analyzer_vol.advance_with_tick(
            now_ms=t_v + 500,
            mid_prices={**base_mids, "CORP-AAA-5Y": mid_adv},
            market_contexts={"CORP-AAA-5Y": MarketContextObservation(vol_annual=0.16)},
        )
        analyzer_vol.advance_with_tick(
            now_ms=t_v + 1000,
            mid_prices={**base_mids, "CORP-AAA-5Y": mid_adv},
        )
        t_v += 2000

    res_vol = analyzer_vol.analyze_symbol("CORP-AAA-5Y", now_ms=t_v)
    assert res_vol.classification == LossClassification.VOLATILITY_DRIVEN_LOSS
    assert res_vol.evidence.volatility_loss_count == 10
    assert res_vol.evidence.adverse_selection_count == 0
    assert res_vol.recommended_action == RecommendedToxicityAction.MONITOR_CAUTION


def test_delayed_markouts_missing_telemetry_and_symbol_isolation() -> None:
    cfg = load_quant_config()
    analyzer = AdvancedToxicityAnalyzer(
        instruments=cfg.instruments,
        config=ToxicityAnalyzerConfig(min_samples=4, overdue_threshold_ms=1500, expiry_threshold_ms=5000),
    )
    base = {"CORP-AAA-5Y": 100.0, "GOVT-10Y": 100.0}

    # Insufficient evidence before min_samples reached
    analyzer.register_fill(_fill(tid="del-1", seq=1, symbol="CORP-AAA-5Y", ts_ms=10_000, baseline_mids=base))
    early = analyzer.analyze_symbol("CORP-AAA-5Y", now_ms=10_200)
    assert early.classification == LossClassification.INSUFFICIENT_EVIDENCE
    assert early.telemetry_status == ToxicityTelemetryStatus.PARTIAL
    assert early.recommended_action == RecommendedToxicityAction.MONITOR_CAUTION

    # Delayed markout settles at +850ms (between 500ms and 1500ms)
    analyzer.advance_with_tick(now_ms=10_850, mid_prices={**base, "CORP-AAA-5Y": 99.94})
    analyzer.advance_with_tick(now_ms=11_100, mid_prices={**base, "CORP-AAA-5Y": 99.94})
    after_delay = analyzer.analyze_symbol("CORP-AAA-5Y", now_ms=11_100)
    assert after_delay.evidence.settled_count == 1
    assert after_delay.evidence.mean_markout_500_bps == -6.0

    # Isolated overdue + invalid telemetry on GOVT-10Y does NOT corrupt CORP-AAA-5Y
    analyzer.register_fill(_fill(tid="miss-10y", seq=2, symbol="GOVT-10Y", ts_ms=12_000, baseline_mids=base))
    degraded = analyzer.analyze_symbol("GOVT-10Y", now_ms=13_800)
    assert degraded.telemetry_status == ToxicityTelemetryStatus.DEGRADED_OVERDUE

    analyzer.advance_with_tick(now_ms=14_000, mid_prices={"GOVT-10Y": float("nan"), "CORP-AAA-5Y": 100.0})
    stale_10y = analyzer.analyze_symbol("GOVT-10Y", now_ms=14_000)
    ok_corp = analyzer.analyze_symbol("CORP-AAA-5Y", now_ms=14_000)
    assert stale_10y.telemetry_status == ToxicityTelemetryStatus.STALE_INVALID
    assert stale_10y.recommended_action == RecommendedToxicityAction.PAUSE_OR_UNWIND
    assert ok_corp.telemetry_status == ToxicityTelemetryStatus.INSUFFICIENT  # unaffected by GOVT-10Y NaN!

    port = analyzer.analyze_portfolio(now_ms=14_000)
    assert "GOVT-10Y" in port.stale_symbols
    assert "CORP-AAA-5Y" not in port.stale_symbols


def test_duplicate_fill_rejection_causal_gates_recovery_and_deterministic_replay() -> None:
    cfg = load_quant_config()

    def _run_sequence() -> tuple[int, float, LossClassification, float]:
        an = AdvancedToxicityAnalyzer(instruments=cfg.instruments)
        base = {"CORP-AAA-5Y": 100.0, "GOVT-10Y": 100.0}
        t = 10_000

        # Causal check: future tick timestamp does not settle before fill_ts + 500
        assert an.register_fill(_fill(tid="dup-1", seq=1, ts_ms=t, baseline_mids=base)) is True
        # Duplicate trade_id rejected cleanly
        assert an.register_fill(_fill(tid="dup-1", seq=1, ts_ms=t, baseline_mids=base)) is False
        assert an.advance_with_tick(now_ms=t + 400, mid_prices={**base, "CORP-AAA-5Y": 99.80}) == ["dup-1"]
        mid_chk = an.analyze_symbol("CORP-AAA-5Y", now_ms=t + 400)
        assert mid_chk.evidence.settled_count == 0  # +100ms updated, +500ms not reached yet

        # Push 10 genuine toxic fills
        for i in range(10):
            ts = t + i * 200
            an.register_fill(
                _fill(
                    tid=f"tox-{i}",
                    seq=10 + i,
                    ts_ms=ts,
                    baseline_mids=base,
                    imbalance=-0.75,
                    quote_age_ms=150.0,
                )
            )
            an.advance_with_tick(now_ms=ts + 500, mid_prices={**base, "CORP-AAA-5Y": 99.93})
            an.advance_with_tick(now_ms=ts + 1000, mid_prices={**base, "CORP-AAA-5Y": 99.92})
        peak = an.analyze_symbol("CORP-AAA-5Y", now_ms=t + 4_000)

        # Push 30 clean healthy fills -> newest window recovers completely
        t_rec = t + 20_000
        for j in range(30):
            ts = t_rec + j * 1_600
            an.register_fill(_fill(tid=f"ok-{j}", seq=100 + j, ts_ms=ts, baseline_mids=base))
            an.advance_with_tick(now_ms=ts + 500, mid_prices={**base, "CORP-AAA-5Y": 100.03})
            an.advance_with_tick(now_ms=ts + 1000, mid_prices={**base, "CORP-AAA-5Y": 100.04})
        rec = an.analyze_symbol("CORP-AAA-5Y", now_ms=t_rec + 50_000)
        return (
            rec.evidence.duplicate_fills_ignored,
            peak.toxicity_score,
            rec.classification,
            rec.toxicity_score,
        )

    dup_cnt, peak_tox, rec_cls, rec_tox = _run_sequence()
    assert dup_cnt == 1
    assert peak_tox >= 0.65
    assert rec_cls == LossClassification.RANDOM_NOISE
    assert rec_tox < 0.20

    # Exact deterministic replay
    assert _run_sequence() == _run_sequence()
