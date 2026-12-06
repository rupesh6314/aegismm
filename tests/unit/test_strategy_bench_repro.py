from app.config import load_quant_config
from app.strategy import ASNoDefenseStrategy, AegisMMStrategy, NaiveFixedSpreadStrategy
from app.strategy_bench import generate_market_path, run_strategy_benchmark, simulate_episode


def test_strategy_same_seed_gives_identical_results() -> None:
    cfg = load_quant_config()
    path1 = generate_market_path("predator_on", 1007, cfg, num_ticks=60)
    path2 = generate_market_path("predator_on", 1007, cfg, num_ticks=60)

    aegis1 = simulate_episode(
        strategy_name="AegisMM",
        strategy=AegisMMStrategy(
            gamma=cfg.gamma,
            kappa=cfg.kappa,
            horizon_years=cfg.horizon_years,
            include_bond_analytics=False,
        ),
        path=path1,
        cfg=cfg,
        enforce_invariants=True,
        enforce_kill_switch=True,
        adaptive_toxicity=True,
    )
    aegis2 = simulate_episode(
        strategy_name="AegisMM",
        strategy=AegisMMStrategy(
            gamma=cfg.gamma,
            kappa=cfg.kappa,
            horizon_years=cfg.horizon_years,
            include_bond_analytics=False,
        ),
        path=path2,
        cfg=cfg,
        enforce_invariants=True,
        enforce_kill_switch=True,
        adaptive_toxicity=True,
    )
    assert aegis1 == aegis2
    assert aegis1["committed_violations"] == 0
    assert aegis1["double_fills"] == 0
    assert aegis1["inventory_cap_breaches"] == 0

    as1 = simulate_episode(
        strategy_name="AS_NoDefense",
        strategy=ASNoDefenseStrategy(
            gamma=cfg.gamma,
            kappa=cfg.kappa,
            horizon_years=cfg.horizon_years,
            enable_kill_switch=False,
            include_bond_analytics=False,
        ),
        path=path1,
        cfg=cfg,
        enforce_invariants=False,
        enforce_kill_switch=False,
        adaptive_toxicity=False,
    )
    as2 = simulate_episode(
        strategy_name="AS_NoDefense",
        strategy=ASNoDefenseStrategy(
            gamma=cfg.gamma,
            kappa=cfg.kappa,
            horizon_years=cfg.horizon_years,
            enable_kill_switch=False,
            include_bond_analytics=False,
        ),
        path=path2,
        cfg=cfg,
        enforce_invariants=False,
        enforce_kill_switch=False,
        adaptive_toxicity=False,
    )
    assert as1 == as2

    naive1 = simulate_episode(
        strategy_name="NaiveFixedSpread",
        strategy=NaiveFixedSpreadStrategy(fixed_half_spread_bps=3.5),
        path=path1,
        cfg=cfg,
        enforce_invariants=False,
        enforce_kill_switch=False,
        adaptive_toxicity=False,
    )
    naive2 = simulate_episode(
        strategy_name="NaiveFixedSpread",
        strategy=NaiveFixedSpreadStrategy(fixed_half_spread_bps=3.5),
        path=path2,
        cfg=cfg,
        enforce_invariants=False,
        enforce_kill_switch=False,
        adaptive_toxicity=False,
    )
    assert naive1 == naive2


def test_bench_output_reproducible_for_fixed_seeds() -> None:
    run1 = run_strategy_benchmark(quick=True)
    run2 = run_strategy_benchmark(quick=True)
    assert run1["config_hash"] == run2["config_hash"]
    assert run1["eval_seeds"] == run2["eval_seeds"]
    assert run1["invariants"] == run2["invariants"]
    assert run1["regimes"] == run2["regimes"]
