import json
import math
from pathlib import Path
import subprocess

from app.bond_analytics import compute_bond_risk_metrics
from app.config import load_quant_config
from app.invariant_port import (
    PortFillInput,
    PortPolicyConfig,
    evaluate_fill_python_port,
)
from app.models import Side
from app.toxicity import ToxicityTracker


def test_python_toxicity_dv01_parallel_rate_shift_2y_to_15y() -> None:
    cfg = load_quant_config()
    tracker = ToxicityTracker(toxic_threshold_bps=1.5, instruments=cfg.instruments)

    base_mids = {sym: spec.ref_price for sym, spec in cfg.instruments.items()}
    shocked_mids = {}
    for sym, spec in cfg.instruments.items():
        metrics = compute_bond_risk_metrics(spec, spec.ref_price, 0)
        # Parallel +10 bps upward yield move -> price drop proportional to modified duration
        shocked_mids[sym] = round(spec.ref_price * (1.0 - metrics.modified_duration * 0.0010), 4)

    for idx, (sym, base_px) in enumerate(base_mids.items()):
        tracker.register_fill(
            trade_id=f"macro-{sym}",
            seq=idx + 1,
            symbol=sym,
            side=Side.BUY,
            fill_price=base_px,
            quantity=10,
            fill_ts_ms=10_000,
            baseline_mids=base_mids,
        )

    updates_500 = dict(tracker.advance_with_tick(10_500, shocked_mids))
    assert len(updates_500) == 6
    assert all(is_toxic is False for is_toxic in updates_500.values())


def test_python_toxicity_per_symbol_isolation_orphan_expiry_and_ordering() -> None:
    cfg = load_quant_config()
    tracker = ToxicityTracker(toxic_threshold_bps=1.5, instruments=cfg.instruments)

    # Missing markout for GOVT-10Y marks only GOVT-10Y stale after 1500ms, not CORP-AAA-5Y
    tracker.register_fill(
        trade_id="missing-10y",
        seq=1,
        symbol="GOVT-10Y",
        side=Side.BUY,
        fill_price=100.0,
        quantity=10,
        fill_ts_ms=1_000,
        baseline_mids={"GOVT-10Y": 100.0, "CORP-AAA-5Y": 101.25},
    )
    snap_overdue = tracker.get_rolling_metrics(window_size=30, now_ms=2_700, min_samples=8)
    assert snap_overdue.overdue_unsettled_count == 1
    assert snap_overdue.stale_symbols == ("GOVT-10Y",)
    assert snap_overdue.telemetry_stale is False

    # Orphan expires at 5000ms without locking system
    snap_expired = tracker.get_rolling_metrics(window_size=30, now_ms=6_500, min_samples=8)
    assert snap_expired.overdue_unsettled_count == 0
    assert snap_expired.expired_orphan_count == 1
    assert snap_expired.stale_symbols == ()

    # NaN mid triggers symbol-level invalid flag and clears cleanly on valid mid
    tracker.advance_with_tick(7_000, {"GOVT-10Y": math.nan, "CORP-AAA-5Y": 101.25})
    assert "GOVT-10Y" in tracker.get_rolling_metrics(now_ms=7_000).stale_symbols
    assert "CORP-AAA-5Y" not in tracker.get_rolling_metrics(now_ms=7_000).stale_symbols
    tracker.advance_with_tick(7_100, {"GOVT-10Y": 100.0, "CORP-AAA-5Y": 101.25})
    assert tracker.get_rolling_metrics(now_ms=7_100).stale_symbols == ()

    # Ordering strictly fill_ts_ms DESC for rolling 30 window
    for i in range(30):
        tracker.register_fill(
            trade_id=f"old-tox-{i}",
            seq=10 + i,
            symbol="GOVT-2Y",
            side=Side.BUY,
            fill_price=100.0,
            quantity=10,
            fill_ts_ms=20_000 + i * 100,
            baseline_mids={"GOVT-2Y": 100.0},
        )
    tracker.advance_with_tick(24_000, {"GOVT-2Y": 99.90})
    assert tracker.get_rolling_metrics(window_size=30, now_ms=24_000, min_samples=8).toxic_fill_rate == 1.0

    for i in range(30):
        tracker.register_fill(
            trade_id=f"new-ok-{i}",
            seq=100 + i,
            symbol="GOVT-2Y",
            side=Side.BUY,
            fill_price=100.0,
            quantity=10,
            fill_ts_ms=50_000 + i * 100,
            baseline_mids={"GOVT-2Y": 100.0},
        )
    tracker.advance_with_tick(54_000, {"GOVT-2Y": 100.05})
    recovered = tracker.get_rolling_metrics(window_size=30, now_ms=54_000, min_samples=8)
    assert recovered.settled_count == 30
    assert recovered.toxic_fill_rate == 0.0


def test_python_port_symbol_stale_and_invalid_inputs() -> None:
    cfg = load_quant_config()
    policy = PortPolicyConfig(
        initial_capital=cfg.initial_capital,
        default_max_inventory=cfg.default_max_inventory,
        max_inventory_by_symbol=cfg.max_inventory_by_symbol,
        max_notional_exposure=cfg.max_notional_exposure,
        max_drawdown_pct=cfg.max_drawdown_pct,
        max_toxic_fill_rate=cfg.max_toxic_fill_rate,
        warn_toxic_fill_rate=cfg.warn_toxic_fill_rate,
        toxic_min_samples=8,
        warn_spread_mult=1.65,
        crit_spread_mult=2.6,
        max_quote_age_ms=cfg.max_quote_age_ms,
        max_clock_skew_ms=cfg.max_clock_skew_ms,
        fat_finger_mode=cfg.fat_finger_mode,
        max_price_band_pct=cfg.max_price_band_pct,
        max_yield_band_bps=cfg.max_yield_band_bps,
    )
    nan_fill = evaluate_fill_python_port(
        PortFillInput(
            symbol="GOVT-10Y",
            side="BUY",
            fill_price=float("nan"),
            quantity=10,
            mid_price_at_fill=100.0,
            counterparty_type="NOISE_FLOW",
            quote_age_ms=10.0,
            ts_ms=1_000,
        ),
        policy=policy,
        positions={},
        instruments=cfg.instruments,
        halted=False,
        blackout_active=False,
        total_equity_pnl=0.0,
        peak_equity_pnl=0.0,
        rolling_toxic_fill_rate=0.0,
        settled_sample_count=0,
    )
    assert nan_fill.allowed is False
    assert nan_fill.rule_codes == ("INVALID_INPUT",)

    sym_stale = evaluate_fill_python_port(
        PortFillInput(
            symbol="GOVT-10Y",
            side="BUY",
            fill_price=100.0,
            quantity=10,
            mid_price_at_fill=100.0,
            counterparty_type="NOISE_FLOW",
            quote_age_ms=10.0,
            ts_ms=1_000,
        ),
        policy=policy,
        positions={},
        instruments=cfg.instruments,
        halted=False,
        blackout_active=False,
        total_equity_pnl=0.0,
        peak_equity_pnl=0.0,
        rolling_toxic_fill_rate=0.0,
        settled_sample_count=0,
        symbol_telemetry_stale=True,
    )
    assert sym_stale.allowed is False
    assert "MAX_TOXIC_FILL_RATE" in sym_stale.rule_codes


def test_python_toxicity_matches_typescript_regret_tracker() -> None:
    cfg = load_quant_config()
    root_dir = Path(__file__).resolve().parents[2]
    regret_dist = root_dir / "src" / "gateway" / "dist" / "regret.js"
    config_dist = root_dir / "src" / "gateway" / "dist" / "config.js"
    assert regret_dist.is_file() and config_dist.is_file()

    base_mids = {sym: spec.ref_price for sym, spec in cfg.instruments.items()}
    # Step A: parallel +8 bps yield shift at +500ms -> 0 false toxic
    parallel_mids = {}
    for sym, spec in cfg.instruments.items():
        m = compute_bond_risk_metrics(spec, spec.ref_price, 0)
        parallel_mids[sym] = round(spec.ref_price * (1.0 - m.modified_duration * 0.0008), 4)

    # Step B: idiosyncratic -6 bps snipe on GOVT-10Y only (peers flat) -> toxic
    snipe_mids = dict(parallel_mids)
    snipe_mids["GOVT-10Y"] = round(parallel_mids["GOVT-10Y"] * (1.0 - 0.0006), 4)

    py_tracker = ToxicityTracker(toxic_threshold_bps=1.5, instruments=cfg.instruments)
    py_tracker.register_fill(
        trade_id="par-1",
        seq=1,
        symbol="INFRA-15Y",
        side=Side.BUY,
        fill_price=base_mids["INFRA-15Y"],
        quantity=10,
        fill_ts_ms=10_000,
        baseline_mids=base_mids,
    )
    u1_py = dict(py_tracker.advance_with_tick(10_500, parallel_mids))
    u1b_py = dict(py_tracker.advance_with_tick(11_000, parallel_mids))

    py_tracker.register_fill(
        trade_id="par-2",
        seq=2,
        symbol="GOVT-10Y",
        side=Side.BUY,
        fill_price=parallel_mids["GOVT-10Y"],
        quantity=10,
        fill_ts_ms=12_000,
        baseline_mids=parallel_mids,
    )
    u2_py = dict(py_tracker.advance_with_tick(12_500, snipe_mids))
    u2b_py = dict(py_tracker.advance_with_tick(13_000, snipe_mids))
    # Duplicate fill registration must be idempotent in both Python & TypeScript
    py_tracker.register_fill(
        trade_id="par-2",
        seq=2,
        symbol="GOVT-10Y",
        side=Side.BUY,
        fill_price=parallel_mids["GOVT-10Y"],
        quantity=10,
        fill_ts_ms=12_000,
        baseline_mids=parallel_mids,
    )
    py_snap = py_tracker.get_rolling_metrics(window_size=30, now_ms=13_000, min_samples=8)

    node_script = f"""
import {{ loadGatewayConfig }} from {json.dumps(config_dist.as_uri())};
import {{ RegretTracker }} from {json.dumps(regret_dist.as_uri())};
const cfg = loadGatewayConfig();
const tr = new RegretTracker(1.5);
tr.setInstruments(cfg.instruments);
const baseMids = {json.dumps(base_mids)};
const parallelMids = {json.dumps(parallel_mids)};
const snipeMids = {json.dumps(snipe_mids)};
const noopDb = {{ query: async () => ({{ rows: [] }}) }};

tr.registerFill({{
  order_id: 'par-1', trade_id: 'par-1', seq: 1, symbol: 'INFRA-15Y', side: 'BUY',
  fill_price: baseMids['INFRA-15Y'], quantity: 10, mid_price_at_fill: baseMids['INFRA-15Y'],
  fair_value_at_fill: baseMids['INFRA-15Y'], counterparty_type: 'NOISE_FLOW', quote_age_ms: 10, snipe_score: 0, ts_ms: 10000
}}, baseMids);
const u1 = await tr.advanceWithTick(10500, parallelMids, noopDb);
const u1b = await tr.advanceWithTick(11000, parallelMids, noopDb);

tr.registerFill({{
  order_id: 'par-2', trade_id: 'par-2', seq: 2, symbol: 'GOVT-10Y', side: 'BUY',
  fill_price: parallelMids['GOVT-10Y'], quantity: 10, mid_price_at_fill: parallelMids['GOVT-10Y'],
  fair_value_at_fill: parallelMids['GOVT-10Y'], counterparty_type: 'NOISE_FLOW', quote_age_ms: 10, snipe_score: 0, ts_ms: 12000
}}, parallelMids);
const u2 = await tr.advanceWithTick(12500, snipeMids, noopDb);
const u2b = await tr.advanceWithTick(13000, snipeMids, noopDb);
tr.registerFill({{
  order_id: 'par-2', trade_id: 'par-2', seq: 2, symbol: 'GOVT-10Y', side: 'BUY',
  fill_price: parallelMids['GOVT-10Y'], quantity: 10, mid_price_at_fill: parallelMids['GOVT-10Y'],
  fair_value_at_fill: parallelMids['GOVT-10Y'], counterparty_type: 'NOISE_FLOW', quote_age_ms: 10, snipe_score: 0, ts_ms: 12000
}}, parallelMids);
const snap = tr.getRollingMetrics(30, 13000, 8);
console.log(JSON.stringify({{
  par1: (u1b.find(x => x.trade_id === 'par-1') ?? u1.find(x => x.trade_id === 'par-1')).is_toxic_fill,
  par2: (u2b.find(x => x.trade_id === 'par-2') ?? u2.find(x => x.trade_id === 'par-2')).is_toxic_fill,
  rate: snap.toxicFillRate,
  settled: snap.settledCount,
  dups: tr.getDuplicateFillCount()
}}));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", node_script],
        cwd=str(root_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    ts_res = json.loads(proc.stdout.strip())
    assert (u1b_py.get("par-1", u1_py.get("par-1"))) == ts_res["par1"] is False
    assert (u2b_py.get("par-2", u2_py.get("par-2"))) == ts_res["par2"] is True
    assert abs(py_snap.toxic_fill_rate - ts_res["rate"]) < 1e-9
    assert py_snap.settled_count == ts_res["settled"] == 2
    assert py_tracker.duplicate_fill_count == ts_res["dups"] == 1

