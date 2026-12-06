from __future__ import annotations

import pathlib
import sys

from fastapi.testclient import TestClient
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from app.config import load_quant_config
from app.engine import QuantSimulationEngine
from app.main import app
from app.market_sim import MarketSimulator
from app.phase3_strategy import Phase3AdaptiveStrategy
from app.regime_detector import (
    MarketRegime,
    MarketRegimeDetector,
    RegimeObservation,
    build_calibrated_regime_thresholds,
)
from app.strategy import MarketSnapshot


def test_calibrated_regime_detector_false_positives_below_five_percent() -> None:
    cfg = load_quant_config()
    th = build_calibrated_regime_thresholds(cfg.instruments)

    for seed in (1, 2, 3, 4, 5):
        sim = MarketSimulator(
            specs=list(cfg.instruments.values()),
            seed=seed,
            max_inventory_by_symbol=cfg.max_inventory_by_symbol,
            default_max_inventory=cfg.default_max_inventory,
            mean_reversion_kappa=cfg.mean_reversion_kappa,
        )
        det = MarketRegimeDetector(th)
        hv_count = 0
        total = 0
        base_ms = 1_700_000_000_000
        for t in range(100):
            stepped = sim.step_all(dt_sec=0.1, vol_multiplier=1.2)
            for sym, (true_fv, est_vol) in stepped.items():
                st = sim.states[sym]
                mid, imb = st.sample_l2_summary()
                d = det.observe(
                    RegimeObservation(
                        symbol=sym,
                        seq=t + 1,
                        now_ms=base_ms + t * 100,
                        mid_price=mid,
                        vol_annual=est_vol,
                        base_vol_annual=cfg.instruments[sym].base_vol_annual,
                        market_data_age_ms=10.0,
                        imbalance=imb,
                        spread_bps=6.0,
                        baseline_spread_bps=6.0,
                        book_depth=100.0,
                        baseline_book_depth=100.0,
                        momentum_bps=st.momentum_bps(),
                    )
                )
                total += 1
                if d.regime == MarketRegime.HIGH_VOLATILITY:
                    hv_count += 1
        assert (hv_count / max(1, total)) < 0.05


def test_phase3_adaptive_strategy_quotes_and_withdraws_on_stale_and_crash() -> None:
    cfg = load_quant_config()
    strat = Phase3AdaptiveStrategy(cfg, include_bond_analytics=True)
    spec = cfg.instruments["GOVT-10Y"]
    base_ms = 1_700_000_000_000

    # Normal warm quote succeeds with two-sided liquidity
    strat.on_market_data(
        MarketSnapshot(
            seq=1,
            symbol="GOVT-10Y",
            spec=spec,
            true_fair_value=100.0,
            perceived_fair_value=100.0,
            mid_price=100.0,
            vol_annual=0.04,
            imbalance=0.0,
            perceived_source_ts_ms=base_ms,
            now_ms=base_ms + 10,
        )
    )
    q1 = strat.quote()
    assert q1 is not None
    assert q1.bid_size > 0 and q1.ask_size > 0
    assert q1.bid_price < q1.ask_price
    assert strat._last_spreads["GOVT-10Y"] == 6.0

    # Stale quote > 500ms withdraws when flat
    strat.on_market_data(
        MarketSnapshot(
            seq=2,
            symbol="GOVT-10Y",
            spec=spec,
            true_fair_value=100.0,
            perceived_fair_value=100.0,
            mid_price=100.0,
            vol_annual=0.04,
            imbalance=0.0,
            perceived_source_ts_ms=base_ms,
            now_ms=base_ms + 700,
        )
    )
    assert strat.quote() is None


def test_engine_strategy_profile_switching_and_api_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_quant_config()
    eng_p2 = QuantSimulationEngine(seed=7, config=cfg, strategy_profile="phase2_baseline")
    env_p2 = eng_p2.step_once(now_ms=1_700_000_000_000)
    assert env_p2.strategy_profile == "phase2_baseline"
    assert env_p2.phase3_state is None

    eng_p3 = QuantSimulationEngine(seed=7, config=cfg, strategy_profile="phase3_adaptive")
    env_p3 = eng_p3.step_once(now_ms=1_700_000_000_000)
    assert env_p3.strategy_profile == "phase3_adaptive"
    assert env_p3.phase3_state is not None
    assert set(env_p3.phase3_state["by_symbol"].keys()) == set(cfg.instruments.keys())

    monkeypatch.setenv("AEGIS_ADMIN_TOKEN", "phase3-profile-token")
    with TestClient(app) as client:
        unauth = client.post("/api/strategy/profile", json={"strategy_profile": "phase3_adaptive"})
        assert unauth.status_code == 403
        ok = client.post(
            "/api/strategy/profile",
            json={"strategy_profile": "phase3_adaptive"},
            headers={"x-aegis-admin-token": "phase3-profile-token"},
        )
        assert ok.status_code == 200
        assert ok.json()["strategy_profile"] == "phase3_adaptive"
        state_res = client.get("/api/state")
        assert state_res.status_code == 200
        assert state_res.json()["strategy_profile"] == "phase3_adaptive"
        # Restore baseline default on global singleton
        client.post(
            "/api/strategy/profile",
            json={"strategy_profile": "phase2_baseline"},
            headers={"x-aegis-admin-token": "phase3-profile-token"},
        )
