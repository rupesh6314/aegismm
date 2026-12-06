from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from app.bond_analytics import compute_bond_risk_metrics, solve_ytm_newton_raphson
from app.config import load_quant_config
from app.engine import QuantSimulationEngine
from app.main import app
from app.market_sim import DEFAULT_INSTRUMENTS
from app.models import CounterpartyType, FillProposal, MonotonicWallClock, PolicyFeedback, Side
from app.predator import AdversarialPredator
from app.quoter import AvellanedaStoikovQuoter


def test_avellaneda_stoikov_spread_widens_with_volatility() -> None:
    quoter = AvellanedaStoikovQuoter(gamma=0.5, kappa=20.0, horizon_years=1e-4)
    spec = DEFAULT_INSTRUMENTS[0]

    q_low_vol = quoter.compute_quote(
        spec=spec,
        seq=1,
        true_fair_value=100.0,
        perceived_fair_value=100.0,
        vol_annual=0.04,
        inventory=0,
        perceived_source_ts_ms=1000,
        now_ms=1000,
    )
    q_high_vol = quoter.compute_quote(
        spec=spec,
        seq=2,
        true_fair_value=100.0,
        perceived_fair_value=100.0,
        vol_annual=0.20,
        inventory=0,
        perceived_source_ts_ms=1100,
        now_ms=1100,
    )
    q_long_inv = quoter.compute_quote(
        spec=spec,
        seq=3,
        true_fair_value=100.0,
        perceived_fair_value=100.0,
        vol_annual=0.04,
        inventory=120,
        perceived_source_ts_ms=1200,
        now_ms=1200,
    )

    assert q_high_vol.spread_bps > q_low_vol.spread_bps
    assert q_long_inv.reservation_price < q_low_vol.reservation_price


def test_newton_raphson_ytm_and_dv01_accuracy() -> None:
    spec = DEFAULT_INSTRUMENTS[0]  # 718 bps coupon, 10Y maturity, ref 100.00
    ytm = solve_ytm_newton_raphson(100.0, spec.coupon_bps, spec.maturity_years)
    assert abs(ytm * 100.0 - 7.18) < 0.01

    metrics = compute_bond_risk_metrics(spec, 100.0, inventory=50)
    assert 0.065 < metrics.unit_dv01 < 0.075
    assert abs(metrics.position_dv01 - 50 * metrics.unit_dv01) < 0.01


def test_predator_attacks_stale_quote() -> None:
    quoter = AvellanedaStoikovQuoter()
    predator = AdversarialPredator(seed=1)
    spec = DEFAULT_INSTRUMENTS[0]

    stale_quote = quoter.compute_quote(
        spec=spec,
        seq=10,
        true_fair_value=100.40,
        perceived_fair_value=100.00,
        vol_annual=0.04,
        inventory=0,
        perceived_source_ts_ms=1000,
        now_ms=1600,
    )

    snipe = None
    for _ in range(10):
        snipe = predator.evaluate_and_attack(
            spec=spec,
            quote=stale_quote,
            true_fair_value=100.40,
            momentum_bps=10.0,
            seq=10,
            now_ms=1600,
            aggression=2.5,
        )
        if snipe is not None:
            break

    assert snipe is not None
    assert snipe.counterparty_type == CounterpartyType.PREDATOR
    assert snipe.side == Side.SELL
    assert snipe.quote_age_ms == 600.0


def test_policy_feedback_inventory_rollback() -> None:
    from app.engine import QuantSimulationEngine

    engine = QuantSimulationEngine()
    fill = FillProposal(
        trade_id="rej-rollback-1",
        seq=1,
        symbol="GOVT-10Y",
        side=Side.BUY,
        fill_price=100.0,
        quantity=10,
        mid_price_at_fill=100.0,
        fair_value_at_fill=100.0,
        counterparty_type=CounterpartyType.PREDATOR,
        quote_age_ms=2000.0,
        ts_ms=5000,
    )
    out = []
    engine._register_tentative_fill(fill, out)
    assert engine.inventories["GOVT-10Y"] == 10

    engine.apply_policy_feedback(PolicyFeedback(rejected_trade_ids=["rej-rollback-1"]))
    assert engine.inventories["GOVT-10Y"] == 0


def test_deterministic_order_id_generation() -> None:
    f1 = FillProposal(
        seq=77,
        symbol="GOVT-10Y",
        side=Side.BUY,
        fill_price=100.125,
        quantity=10,
        mid_price_at_fill=100.120,
        fair_value_at_fill=100.130,
        counterparty_type=CounterpartyType.PREDATOR,
        quote_age_ms=15.0,
        ts_ms=999999,
    )
    f2 = FillProposal(
        seq=77,
        symbol="GOVT-10Y",
        side=Side.BUY,
        fill_price=100.125,
        quantity=10,
        mid_price_at_fill=100.120,
        fair_value_at_fill=100.130,
        counterparty_type=CounterpartyType.PREDATOR,
        quote_age_ms=15.0,
        ts_ms=999999,
    )
    assert f1.order_id == f2.order_id
    assert f1.trade_id == f1.order_id


def test_monotonic_wall_clock_and_quote_issued_ts_propagation() -> None:
    wall_samples = [1_700_000_000_000, 1_699_999_000_000]  # simulated backward NTP step
    mono_samples = [100_000_000_000, 100_050_000_000, 100_010_000_000]  # monotonic forward + jitter guard
    idx_w = 0
    idx_m = 0

    def wall_fn() -> int:
        nonlocal idx_w
        val = wall_samples[min(idx_w, len(wall_samples) - 1)]
        idx_w += 1
        return val

    def mono_fn() -> int:
        nonlocal idx_m
        val = mono_samples[min(idx_m, len(mono_samples) - 1)]
        idx_m += 1
        return val

    clock = MonotonicWallClock(wall_ms_fn=wall_fn, mono_ns_fn=mono_fn)
    t1 = clock.now_ms()
    t2 = clock.now_ms()
    assert t1 == 1_700_000_000_050
    assert t2 >= t1

    quoter = AvellanedaStoikovQuoter()
    predator = AdversarialPredator(seed=2)
    spec = DEFAULT_INSTRUMENTS[0]
    quote = quoter.compute_quote(
        spec=spec,
        seq=5,
        true_fair_value=100.2,
        perceived_fair_value=100.0,
        vol_annual=0.04,
        inventory=0,
        perceived_source_ts_ms=t1 - 25,
        now_ms=t1,
    )
    assert quote.quote_issued_ts_ms == t1 - 25
    assert quote.quote_age_ms == 25.0

    fill = None
    for _ in range(25):
        fill = predator.maybe_generate_noise_fill(spec, quote, 100.2, 5, t1, dt_sec=1.0)
        if fill is not None:
            break
    assert fill is not None
    assert fill.quote_issued_ts_ms == quote.quote_issued_ts_ms


def test_quant_engine_policy_feedback_dedup_and_halt_latch() -> None:
    cfg = load_quant_config()
    engine = QuantSimulationEngine(config=cfg)

    halt_fb = PolicyFeedback(
        event_id="evt-halt-1",
        halted=True,
        halt_reason="MAX_DRAWDOWN_KILL_SWITCH",
        toxic_fill_rate=0.25,
        adaptive_spread_mult=2.0,
        rejected_trade_ids=["t-1"],
        synced_inventories={"GOVT-10Y": 10},
    )
    engine.apply_policy_feedback(halt_fb)
    assert engine.policy.halted is True
    assert engine.inventories["GOVT-10Y"] == 10

    # Unauthorized / stale unhalt event must NOT release halt latch while halted
    unhalt_stale = PolicyFeedback(
        event_id="evt-stale-unhalt",
        halted=False,
        halt_reason=None,
        toxic_fill_rate=0.0,
        adaptive_spread_mult=1.0,
        synced_inventories={"GOVT-10Y": 99},
        reset_authorized=False,
    )
    engine.apply_policy_feedback(unhalt_stale)
    assert engine.policy.halted is True
    assert engine.inventories["GOVT-10Y"] == 10

    # Duplicate event_id must be ignored idempotently
    dup_fb = PolicyFeedback(
        event_id="evt-halt-1",
        halted=True,
        halt_reason="SHOULD_BE_IGNORED",
        adaptive_spread_mult=9.9,
        synced_inventories={"GOVT-10Y": -50},
    )
    engine.apply_policy_feedback(dup_fb)
    assert engine.inventories["GOVT-10Y"] == 10
    assert engine.policy.adaptive_spread_mult == 2.0

    # Explicit reset_authorized=True releases halt latch
    auth_unhalt = PolicyFeedback(
        event_id="evt-reset-1",
        halted=False,
        halt_reason=None,
        toxic_fill_rate=0.0,
        adaptive_spread_mult=1.0,
        reset_authorized=True,
    )
    engine.apply_policy_feedback(auth_unhalt)
    assert engine.policy.halted is False


def test_quant_api_fail_closed_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AEGIS_ADMIN_TOKEN", raising=False)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        for path, payload in [
            ("/api/chaos", {"latency_ms": 10}),
            ("/api/shock", {"symbol": "GOVT-10Y", "bps_jump": 5}),
            ("/api/policy", {"halted": True}),
            ("/api/reset", None),
            ("/api/postmortem", {"telemetry": {}, "chaos": {}, "recent_violations": [], "recent_regrets": []}),
        ]:
            res = client.post(path, json=payload) if payload is not None else client.post(path)
            assert res.status_code == 403

        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws/stream"):
                pass
        assert exc.value.code == 1008

    monkeypatch.setenv("AEGIS_ADMIN_TOKEN", "quant-phase16-secret")
    with TestClient(app) as client:
        assert client.post("/api/shock", json={"symbol": "GOVT-10Y", "bps_jump": 5}).status_code == 403
        assert client.post("/api/postmortem", json={"telemetry": {}}).status_code == 403
        ok = client.post(
            "/api/shock",
            json={"symbol": "GOVT-10Y", "bps_jump": 5},
            headers={"x-aegis-admin-token": "quant-phase16-secret"},
        )
        assert ok.status_code == 200
        ok_pm = client.post(
            "/api/postmortem",
            json={"telemetry": {}, "chaos": {}, "recent_violations": [], "recent_regrets": []},
            headers={"x-aegis-admin-token": "quant-phase16-secret"},
        )
        assert ok_pm.status_code == 200

        with pytest.raises(WebSocketDisconnect) as exc2:
            with client.websocket_connect("/ws/stream", headers={"x-aegis-admin-token": "wrong"}):
                pass
        assert exc2.value.code == 1008

        with client.websocket_connect(
            "/ws/stream",
            headers={"x-aegis-admin-token": "quant-phase16-secret"},
        ) as ws:
            msg = ws.receive_json()
            assert msg["type"] == "TICK_BUNDLE"


def test_default_instruments_and_day_count_conventions() -> None:
    from app.bond_analytics import compute_accrued_interest, solve_ytm_newton_raphson
    from app.market_sim import DEFAULT_INSTRUMENTS

    symbols = {spec.symbol for spec in DEFAULT_INSTRUMENTS}
    assert symbols == {
        "GOVT-2Y",
        "NBFC-AA-3Y",
        "CORP-AAA-5Y",
        "PSU-AAA-7Y",
        "GOVT-10Y",
        "INFRA-15Y",
    }

    # Day-count conventions produce distinct accrued interest & consistent YTM behavior
    accr_act_365 = compute_accrued_interest(0.0915, 100.0, 2, "ACT/365", elapsed_days=90)
    accr_30_360 = compute_accrued_interest(0.0915, 100.0, 2, "30/360", elapsed_days=90)
    accr_act_act = compute_accrued_interest(0.0915, 100.0, 2, "ACT/ACT", elapsed_days=90, period_days=182)
    assert abs(accr_act_365 - 100.0 * 0.0915 * (90.0 / 365.0)) < 1e-9
    assert abs(accr_30_360 - 100.0 * 0.0915 * (90.0 / 360.0)) < 1e-9
    assert accr_30_360 > accr_act_act > accr_act_365

    ytm_reset = solve_ytm_newton_raphson(100.0, 718, 10.0, 100.0, 2)
    assert abs(ytm_reset * 100.0 - 7.1798) < 0.001
    ytm_stub = solve_ytm_newton_raphson(99.6, 915, 3.0, 100.0, 2, day_count="ACT/365", days_since_last_coupon=90)
    assert 0.05 < ytm_stub < 0.15
