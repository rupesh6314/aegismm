from __future__ import annotations

import copy
import math

from app.latency_monitor import (
    LatencyExecutionMonitor,
    LatencyHealthState,
    LatencyRecommendation,
    LatencySample,
    LatencyThresholds,
    OrderLifecycleState,
)


def _sample(
    *,
    seq: int,
    now_ms: int,
    symbol: str = "CORP-AAA-5Y",
    md_age: float = 10.0,
    ingest_lag: float = 5.0,
    compute_ms: float = 0.5,
    submit_ms: float = 1.0,
    ack_ms: float = 12.0,
    fill_notify_ms: float | None = 15.0,
    skew_ms: float = 0.0,
    transport_error: bool = False,
) -> LatencySample:
    src = float(now_ms) - md_age + skew_ms
    ing = src + ingest_lag - skew_ms
    dec_start = float(now_ms) - submit_ms - ack_ms - compute_ms
    dec_done = dec_start + compute_ms
    sub_sent = dec_done + submit_ms
    ack_recv = sub_sent + ack_ms
    fill_evt = sub_sent if fill_notify_ms is not None else None
    fill_recv = (fill_evt + fill_notify_ms) if (fill_evt is not None and fill_notify_ms is not None) else None
    return LatencySample(
        seq=seq,
        now_ms=now_ms,
        symbol=symbol,
        md_source_ts_ms=src,
        md_ingested_ts_ms=ing,
        decision_start_ms=dec_start,
        decision_done_ms=dec_done,
        submit_sent_ms=sub_sent,
        ack_received_ms=ack_recv,
        fill_event_ts_ms=fill_evt,
        fill_received_ms=fill_recv,
        transport_error=transport_error,
    )


def test_normal_latency_and_distinct_eight_metrics() -> None:
    mon = LatencyExecutionMonitor()
    dec = None
    for i in range(6):
        dec = mon.observe(
            _sample(
                seq=i + 1,
                now_ms=10_000 + i * 100,
                md_age=15.0,
                ingest_lag=6.0,
                compute_ms=0.8,
                submit_ms=1.5,
                ack_ms=18.0,
                fill_notify_ms=22.0,
            )
        )
    assert dec is not None
    assert dec.health_state == LatencyHealthState.HEALTHY
    assert dec.recommendation == LatencyRecommendation.NORMAL_QUOTING
    assert dec.quote_safe is True
    assert dec.metrics.md_event_age_ms == 15.0
    assert dec.metrics.md_ingestion_delay_ms == 6.0
    assert dec.metrics.decision_compute_ms == 0.8
    assert dec.metrics.quote_submit_ms == 1.5
    assert dec.metrics.exchange_ack_ms == 18.0
    assert dec.metrics.fill_notify_ms == 22.0
    assert dec.metrics.end_to_end_ms == 34.5
    assert dec.metrics.clock_skew_ms == 0.0


def test_gradual_latency_deterioration_and_single_spike_resilience() -> None:
    mon = LatencyExecutionMonitor()
    # Healthy baseline (5 ticks)
    for i in range(5):
        d = mon.observe(_sample(seq=i + 1, now_ms=1000 + i * 100, md_age=12.0, ack_ms=15.0))
        assert d.health_state == LatencyHealthState.HEALTHY

    # Single isolated 290ms spike should NOT immediately flip state
    blip = mon.observe(_sample(seq=6, now_ms=1600, md_age=120.0, ack_ms=290.0))
    assert blip.health_state == LatencyHealthState.HEALTHY
    # Resume 2 normal ticks after isolated blip
    mon.observe(_sample(seq=7, now_ms=1700, md_age=12.0, ack_ms=15.0))
    mon.observe(_sample(seq=8, now_ms=1800, md_age=12.0, ack_ms=15.0))

    # Gradual sustained deterioration -> DEGRADED -> HIGH_LATENCY
    seen_degraded = False
    d_last = blip
    for j in range(6):
        d_last = mon.observe(
            _sample(
                seq=9 + j,
                now_ms=1900 + j * 100,
                md_age=95.0 + j * 35.0,
                ack_ms=80.0 + j * 35.0,
                compute_ms=0.2,  # Fast local compute MUST NOT mask slow acks!
            )
        )
        if d_last.health_state == LatencyHealthState.DEGRADED:
            seen_degraded = True
    assert seen_degraded is True
    assert d_last.health_state == LatencyHealthState.HIGH_LATENCY
    assert d_last.recommendation == LatencyRecommendation.WIDEN_QUOTES
    assert d_last.suggested_quote_ttl_ms < 500.0
    assert d_last.suggested_spread_mult > 1.0


def test_market_data_staleness_and_fast_compute_never_masks_stale_data() -> None:
    mon = LatencyExecutionMonitor()
    # Even with tiny 0.05ms local compute time, md_age=610ms -> STALE_DATA & WITHDRAW_QUOTES
    d_stale = mon.observe(_sample(seq=1, now_ms=5000, md_age=610.0, compute_ms=0.05, ack_ms=10.0))
    assert d_stale.health_state == LatencyHealthState.STALE_DATA
    assert d_stale.recommendation == LatencyRecommendation.WITHDRAW_QUOTES
    assert d_stale.allow_new_quotes is False
    assert d_stale.quote_safe is False

    # Stale quote submission must be rejected even on fresh monitor
    mon2 = LatencyExecutionMonitor()
    rej = mon2.submit_order(
        order_id="stale-ord-1",
        symbol="CORP-AAA-5Y",
        side="BUY",
        quantity=10,
        now_ms=10_000,
        quote_source_ts_ms=9_400.0,  # 600ms old > 500ms
    )
    assert rej.accepted is False
    assert rej.reason_code == "STALE_QUOTE_REJECTED"


def test_clock_skew_and_timestamp_regression_uncertainty() -> None:
    mon = LatencyExecutionMonitor()
    # Remote source_ts_ms 400ms in the future (> 250ms max_clock_skew_ms) -> CLOCK_UNCERTAIN
    d_skew = mon.observe(_sample(seq=1, now_ms=10_000, md_age=10.0, skew_ms=400.0))
    assert d_skew.health_state == LatencyHealthState.CLOCK_UNCERTAIN
    assert d_skew.recommendation == LatencyRecommendation.WITHDRAW_QUOTES
    assert d_skew.allow_new_quotes is False

    # Repeated out-of-order source timestamp regressions trigger CLOCK_UNCERTAIN
    mon2 = LatencyExecutionMonitor()
    mon2.observe(LatencySample(seq=1, now_ms=10_000, symbol="GOVT-10Y", md_source_ts_ms=9_990.0))
    mon2.observe(LatencySample(seq=2, now_ms=10_100, symbol="GOVT-10Y", md_source_ts_ms=9_900.0))
    d_reg = mon2.observe(LatencySample(seq=3, now_ms=10_200, symbol="GOVT-10Y", md_source_ts_ms=9_800.0))
    assert d_reg.health_state == LatencyHealthState.CLOCK_UNCERTAIN
    assert d_reg.metrics.timestamp_regressions >= 2


def test_delayed_and_missing_acknowledgements_trigger_transport_failure() -> None:
    th = LatencyThresholds(ack_timeout_ms=1000, missing_ack_crit=2)
    mon = LatencyExecutionMonitor(th)

    # Order 1 sent, never acked -> pending, NOT confirmed
    sub1 = mon.submit_order(order_id="ord-1", symbol="CORP-AAA-5Y", side="BUY", quantity=10, now_ms=10_000, quote_source_ts_ms=9_990.0)
    assert sub1.accepted is True
    assert sub1.state == OrderLifecycleState.SUBMITTED_PENDING_ACK
    assert sub1.is_confirmed_execution is False
    assert sub1.is_uncertain is True

    # Order 2 sent, never acked
    mon.submit_order(order_id="ord-2", symbol="CORP-AAA-5Y", side="SELL", quantity=10, now_ms=10_050, quote_source_ts_ms=10_040.0)

    # Advance past 1000ms timeout -> both enter TIMED_OUT_UNCERTAIN, state hits TRANSPORT_FAILURE -> EMERGENCY_HALT
    d_fail = mon.observe(_sample(seq=1, now_ms=11_200, md_age=10.0, ack_ms=10.0))
    assert mon.get_order_state("ord-1").state == OrderLifecycleState.TIMED_OUT_UNCERTAIN  # type: ignore[union-attr]
    assert d_fail.health_state == LatencyHealthState.TRANSPORT_FAILURE
    assert d_fail.recommendation == LatencyRecommendation.EMERGENCY_HALT
    assert d_fail.allow_new_quotes is False
    assert d_fail.allow_risk_reducing is False
    assert d_fail.metrics.missing_ack_timeouts == 2


def test_duplicate_out_of_order_and_cancel_replace_races() -> None:
    mon = LatencyExecutionMonitor()

    # Duplicate submission blocked
    s1 = mon.submit_order(order_id="dup-1", symbol="GOVT-10Y", side="BUY", quantity=20, now_ms=1000, quote_source_ts_ms=995.0, event_seq=1)
    s2 = mon.submit_order(order_id="dup-1", symbol="GOVT-10Y", side="BUY", quantity=20, now_ms=1010, quote_source_ts_ms=995.0, event_seq=2)
    assert s1.accepted is True and s2.accepted is False
    assert s2.reason_code == "DUPLICATE_SUBMISSION_BLOCKED"

    # Cancel request MUST NOT mark cancel_confirmed=True
    mon.handle_venue_event(order_id="dup-1", event_type="ACK", now_ms=1020, event_seq=2)
    creq = mon.request_cancel(order_id="dup-1", now_ms=1050, event_seq=3)
    assert creq.accepted is True
    assert creq.state == OrderLifecycleState.CANCEL_REQUESTED
    assert creq.is_cancel_confirmed is False
    assert creq.is_uncertain is True

    # Exchange race: FILL arrives BEFORE cancel completes -> confirmed fill, NOT cancelled!
    race_fill = mon.handle_venue_event(order_id="dup-1", event_type="FILL", now_ms=1070, event_seq=4, filled_delta=20)
    assert race_fill.accepted is True
    assert race_fill.state == OrderLifecycleState.FILLED
    assert race_fill.is_confirmed_execution is True
    assert race_fill.is_cancel_confirmed is False

    # Late CANCEL_CONFIRM after terminal FILLED must NOT un-fill the order!
    late_cc = mon.handle_venue_event(order_id="dup-1", event_type="CANCEL_CONFIRM", now_ms=1090, event_seq=5)
    assert late_cc.accepted is False
    assert mon.get_order_state("dup-1").state == OrderLifecycleState.FILLED  # type: ignore[union-attr]

    # Out-of-order FILL beating ACK + Cancel/Replace lock
    mon.submit_order(order_id="cr-1", symbol="GOVT-2Y", side="SELL", quantity=30, now_ms=2000, quote_source_ts_ms=1995.0, event_seq=1)
    ooo_fill = mon.handle_venue_event(order_id="cr-1", event_type="FILL", now_ms=2010, event_seq=2, filled_delta=10)
    assert ooo_fill.state == OrderLifecycleState.PARTIALLY_FILLED
    assert mon.get_order_state("cr-1").out_of_order_events == 1  # type: ignore[union-attr]
    rep = mon.request_cancel_replace(order_id="cr-1", replace_id="cr-1-rep", now_ms=2020, event_seq=3)
    assert rep.state == OrderLifecycleState.REPLACE_PENDING
    assert rep.is_cancel_confirmed is False
    assert rep.is_uncertain is True
    # Duplicate concurrent replace blocked
    rep_dup = mon.request_cancel_replace(order_id="cr-1", replace_id="cr-1-rep2", now_ms=2025, event_seq=4)
    assert rep_dup.accepted is False


def test_recovery_hysteresis_bounded_memory_and_deterministic_replay() -> None:
    def _run_trace() -> list[tuple[LatencyHealthState, LatencyRecommendation]]:
        th = LatencyThresholds(
            rolling_window=8,
            max_order_history=10,
            min_dwell_transport_failure=3,
            min_dwell_high_latency=2,
            min_dwell_degraded=2,
            failure_recovery_confirm_ticks=3,
            stabilize_confirm_ticks=2,
        )
        mon = LatencyExecutionMonitor(th)
        out: list[tuple[LatencyHealthState, LatencyRecommendation]] = []

        # Bounded order memory check: submit 25 orders (> max_order_history=10)
        for i in range(25):
            oid = f"bnd-{i}"
            mon.submit_order(order_id=oid, symbol="CORP-AAA-5Y", side="BUY", quantity=5, now_ms=100 + i * 10, quote_source_ts_ms=95 + i * 10)
            mon.handle_venue_event(order_id=oid, event_type="ACK", now_ms=105 + i * 10, event_seq=2)
        assert mon.get_order_state("bnd-0") is None
        assert mon.get_order_state("bnd-24") is not None

        # Transport failure -> NaN sample or explicit transport error -> EMERGENCY_HALT
        d_fail = mon.observe(_sample(seq=1, now_ms=1000, transport_error=True))
        out.append((d_fail.health_state, d_fail.recommendation))

        # Immediate healthy tick must stay in EMERGENCY_HALT (dwell + hysteresis)
        d_first_ok = mon.observe(_sample(seq=2, now_ms=1100, md_age=10.0, ack_ms=10.0))
        out.append((d_first_ok.health_state, d_first_ok.recommendation))

        # Sustained healthy stream steps down gradually: EMERGENCY_HALT -> HIGH_LATENCY (RISK_REDUCTION_ONLY) -> ... -> HEALTHY
        for k in range(3, 25):
            dk = mon.observe(_sample(seq=k, now_ms=1000 + k * 100, md_age=10.0, ack_ms=10.0))
            out.append((dk.health_state, dk.recommendation))
        return out

    t1 = _run_trace()
    t2 = _run_trace()
    assert t1 == t2  # Deterministic replay
    assert t1[0] == (LatencyHealthState.TRANSPORT_FAILURE, LatencyRecommendation.EMERGENCY_HALT)
    assert t1[1][0] == LatencyHealthState.TRANSPORT_FAILURE
    assert any(st == LatencyHealthState.HIGH_LATENCY for st, _ in t1[2:])
    assert t1[-1] == (LatencyHealthState.HEALTHY, LatencyRecommendation.NORMAL_QUOTING)


def test_borderline_500ms_and_excessive_e2e_withdraws_quotes() -> None:
    # Exact 500ms md_age leaves 0ms safety budget before Gateway STALE_QUOTE_TTL -> WITHDRAW_QUOTES
    mon_age = LatencyExecutionMonitor()
    d_exact = mon_age.observe(_sample(seq=1, now_ms=5000, md_age=500.0, ack_ms=10.0))
    assert d_exact.health_state == LatencyHealthState.STALE_DATA
    assert d_exact.recommendation == LatencyRecommendation.WITHDRAW_QUOTES
    assert d_exact.allow_new_quotes is False

    # Even with md_age=450ms (< 500ms), sustained ~950ms+ E2E latency withdraws new quotes
    mon_e2e = LatencyExecutionMonitor()
    dec = None
    for k in range(5):
        dec = mon_e2e.observe(
            _sample(
                seq=k + 1,
                now_ms=6000 + k * 100,
                md_age=450.0,
                ack_ms=500.0,
                submit_ms=2.0,
            )
        )
    assert dec is not None
    assert dec.health_state == LatencyHealthState.HIGH_LATENCY
    assert dec.metrics.p95_e2e_ms >= 850.0
    assert dec.recommendation == LatencyRecommendation.WITHDRAW_QUOTES
    assert dec.allow_new_quotes is False
    assert dec.allow_risk_reducing is True
