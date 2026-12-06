from app.config import load_quant_config
from app.market_sim import DEFAULT_INSTRUMENTS
from app.strategy import (
    ASNoDefenseStrategy,
    AegisMMStrategy,
    JumpVolatilityDetector,
    MarketSnapshot,
)
from app.strategy_bench import generate_market_path, simulate_episode


def test_jump_detector_fires_on_synthetic_jump_and_resumes_gradually() -> None:
    det = JumpVolatilityDetector(
        vol_ratio_trigger=2.8,
        return_zscore_trigger=100.0,
        pause_ticks=3,
        cooldown_ticks=10,
        widen_mult=2.5,
    )
    base_vol = 0.04
    d0 = det.observe(symbol="GOVT-10Y", mid_price=100.0, vol_annual=base_vol, base_vol_annual=base_vol)
    assert d0.paused is False
    assert d0.spread_mult == 1.0

    # Synthetic -350 bps crash jump in 1 tick
    d_jump = det.observe(symbol="GOVT-10Y", mid_price=96.5, vol_annual=base_vol * 2.0, base_vol_annual=base_vol)
    assert d_jump.triggered_jump is True
    assert d_jump.paused is True
    assert det.jump_triggers == 1

    # Remaining 2 pause ticks stay paused (total 3 paused ticks)
    d_p2 = det.observe(symbol="GOVT-10Y", mid_price=96.5, vol_annual=base_vol, base_vol_annual=base_vol)
    d_p3 = det.observe(symbol="GOVT-10Y", mid_price=96.5, vol_annual=base_vol, base_vol_annual=base_vol)
    assert d_p2.paused is True
    assert d_p3.paused is True

    # Tick 4 resumes widened and decays monotonically down to 1.0 over cooldown_ticks=10
    mults = []
    for _ in range(11):
        d_res = det.observe(symbol="GOVT-10Y", mid_price=96.5, vol_annual=base_vol, base_vol_annual=base_vol)
        assert d_res.paused is False
        mults.append(d_res.spread_mult)

    assert mults[0] == 2.5
    assert all(mults[i] >= mults[i + 1] for i in range(len(mults) - 1))
    assert mults[-1] == 1.0


def test_jump_detector_silent_under_calm_noise() -> None:
    det = JumpVolatilityDetector(
        vol_ratio_trigger=2.8,
        return_zscore_trigger=100.0,
        pause_ticks=3,
        cooldown_ticks=10,
        widen_mult=2.5,
    )
    mid = 100.0
    for i in range(30):
        # Normal calm +/- 3 bps oscillations
        mid = 100.0 + (0.03 if i % 2 == 0 else -0.03)
        dec = det.observe(symbol="GOVT-10Y", mid_price=mid, vol_annual=0.042, base_vol_annual=0.04)
        assert dec.paused is False
        assert dec.triggered_jump is False
        assert dec.triggered_vol is False
        assert dec.spread_mult == 1.0
    assert det.jump_triggers == 0
    assert det.vol_triggers == 0


def test_jump_detector_quotes_never_crossed() -> None:
    spec = DEFAULT_INSTRUMENTS[0]
    strat = AegisMMStrategy(
        jump_vol_ratio_trigger=2.8,
        jump_return_zscore_trigger=100.0,
        jump_pause_ticks=2,
        jump_cooldown_ticks=6,
        jump_widen_mult=2.5,
        include_bond_analytics=False,
    )
    prices = [100.0, 96.5, 96.5, 96.5, 96.6, 96.6, 96.6, 96.6, 96.6, 96.6]
    for seq, px in enumerate(prices, start=1):
        strat.on_market_data(
            MarketSnapshot(
                seq=seq,
                symbol=spec.symbol,
                spec=spec,
                true_fair_value=px,
                perceived_fair_value=px,
                mid_price=px,
                vol_annual=0.04 if seq < 2 else 0.14,
                imbalance=0.25 if seq % 2 == 0 else -0.25,
                perceived_source_ts_ms=1000 + seq * 100,
                now_ms=1000 + seq * 100,
                adaptive_spread_mult=1.0,
                halted=False,
                freeze_quotes=False,
            )
        )
        q = strat.quote()
        if q is not None:
            assert q.ask_price > q.bid_price
            assert q.spread_bps > 0.0


def test_kill_switch_overshoot_bounded_by_single_step_gap_risk() -> None:
    cfg = load_quant_config()
    triggered_any = False
    for seed in (1, 2, 3, 4, 5):
        path = generate_market_path("extreme_crash", seed, cfg, num_ticks=100)
        ep_aegis = simulate_episode(
            strategy_name="AegisMM",
            strategy=AegisMMStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                jump_vol_ratio_trigger=cfg.jump_vol_ratio_trigger,
                jump_return_zscore_trigger=cfg.jump_return_zscore_trigger,
                jump_pause_ticks=cfg.jump_pause_ticks,
                jump_cooldown_ticks=cfg.jump_cooldown_ticks,
                jump_widen_mult=cfg.jump_widen_mult,
                include_bond_analytics=False,
            ),
            path=path,
            cfg=cfg,
            enforce_invariants=True,
            enforce_kill_switch=True,
            adaptive_toxicity=True,
        )
        ep_ks = simulate_episode(
            strategy_name="AS_NoDefense_KillSwitch",
            strategy=ASNoDefenseStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                enable_kill_switch=True,
                include_bond_analytics=False,
            ),
            path=path,
            cfg=cfg,
            enforce_invariants=False,
            enforce_kill_switch=True,
            adaptive_toxicity=False,
        )
        if ep_ks["kill_switch_triggered"]:
            triggered_any = True
        # Drawdown trigger is 15% ($1,500), but single-tick -1200bps gap across open positions creates gap overshoot;
        # bound: overshoot stays under single-tick crash gap ceiling (< $3,000 / < 30% additional beyond 15% trigger)
        assert ep_aegis["max_drawdown_pct"] < 30.0
        assert ep_ks["overshoot_dollars"] < 3000.0
    assert triggered_any is True
