import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Dict

import pytest

from app.config import load_quant_config
from app.invariant_port import (
    PortFillInput,
    PortPolicyConfig,
    PortPositionState,
    evaluate_fill_python_port,
)
from app.strategy_bench import export_parity_traces


ROOT_DIR = Path(__file__).resolve().parents[2]
GOLDEN_VECTORS_PATH = ROOT_DIR / "tests" / "fixtures" / "gateway_golden_vectors.json"


def _build_policy_from_overrides(overrides: Dict[str, Any]) -> PortPolicyConfig:
    cfg = load_quant_config()
    windows = tuple(
        (str(w["startUtcHHMM"]), str(w["endUtcHHMM"]))
        for w in overrides.get("blackoutUtcWindows", [])
    )
    return PortPolicyConfig(
        initial_capital=float(overrides.get("initialCapital", cfg.initial_capital)),
        default_max_inventory=int(overrides.get("defaultMaxInventory", cfg.default_max_inventory)),
        max_inventory_by_symbol=overrides.get("maxInventoryBySymbol", cfg.max_inventory_by_symbol),
        max_notional_exposure=float(overrides.get("maxNotionalExposure", cfg.max_notional_exposure)),
        max_drawdown_pct=float(overrides.get("maxDrawdownPct", cfg.max_drawdown_pct)),
        max_toxic_fill_rate=float(overrides.get("maxToxicFillRate", cfg.max_toxic_fill_rate)),
        warn_toxic_fill_rate=float(overrides.get("warnToxicFillRate", cfg.warn_toxic_fill_rate)),
        toxic_min_samples=int(overrides.get("toxicMinSamples", 8)),
        warn_spread_mult=float(overrides.get("warnSpreadMult", 1.65)),
        crit_spread_mult=float(overrides.get("critSpreadMult", 2.6)),
        max_quote_age_ms=float(overrides.get("maxQuoteAgeMs", cfg.max_quote_age_ms)),
        max_clock_skew_ms=float(overrides.get("maxClockSkewMs", cfg.max_clock_skew_ms)),
        fat_finger_mode=str(overrides.get("fatFingerMode", cfg.fat_finger_mode)),
        max_price_band_pct=float(overrides.get("maxPriceBandPct", cfg.max_price_band_pct)),
        max_yield_band_bps=float(overrides.get("maxYieldBandBps", cfg.max_yield_band_bps)),
        blackout_utc_windows=windows,
    )


def test_python_port_matches_all_typescript_golden_vectors() -> None:
    assert GOLDEN_VECTORS_PATH.is_file(), f"Missing {GOLDEN_VECTORS_PATH}"
    bundle = json.loads(GOLDEN_VECTORS_PATH.read_text(encoding="utf-8"))
    cfg = load_quant_config()
    assert bundle["configHash"] == cfg.config_hash

    vectors = bundle["vectors"]
    assert len(vectors) >= 20

    for vec in vectors:
        policy = _build_policy_from_overrides(vec["policyOverrides"])
        ctx = vec["ctx"]
        positions = {
            sym: PortPositionState(
                symbol=str(p["symbol"]),
                inventory=int(p["inventory"]),
                avg_cost=float(p["avgCost"]),
                realized_pnl=float(p["realizedPnl"]),
                mtm_pnl=float(p["mtmPnl"]),
                last_mid=float(p["lastMid"]),
            )
            for sym, p in ctx["positions"].items()
        }
        fill_raw = vec["fill"]
        raw_fp = fill_raw["fill_price"]
        fp_val = float(raw_fp) if isinstance(raw_fp, (int, float, str)) else float("nan")
        fill = PortFillInput(
            symbol=str(fill_raw["symbol"]),
            side=str(fill_raw["side"]),
            fill_price=fp_val,
            quantity=int(fill_raw["quantity"]),
            mid_price_at_fill=float(fill_raw["mid_price_at_fill"]),
            counterparty_type=str(fill_raw.get("counterparty_type") or ""),
            quote_age_ms=float(fill_raw["quote_age_ms"]),
            ts_ms=int(fill_raw["ts_ms"]),
            quote_issued_ts_ms=(
                float(fill_raw["quote_issued_ts_ms"])
                if fill_raw.get("quote_issued_ts_ms") is not None
                else None
            ),
        )
        out = evaluate_fill_python_port(
            fill,
            policy=policy,
            positions=positions,
            instruments=cfg.instruments,
            halted=bool(ctx["halted"]),
            blackout_active=bool(ctx["chaos"]["blackout_active"]),
            total_equity_pnl=float(ctx["totalEquityPnl"]),
            peak_equity_pnl=float(ctx["peakEquityPnl"]),
            rolling_toxic_fill_rate=float(ctx["rollingToxicFillRate"]),
            settled_sample_count=int(ctx["settledSampleCount"]),
            gateway_now_ms=(float(ctx["gatewayNowMs"]) if ctx.get("gatewayNowMs") is not None else None),
            telemetry_stale=bool(ctx.get("telemetryStale", False)),
            symbol_telemetry_stale=bool(ctx.get("symbolTelemetryStale", False)),
        )
        exp = vec["expected"]
        assert out.allowed == exp["allowed"], f"Vector {vec['name']} allowed mismatch"
        assert list(out.rule_codes) == exp["ruleCodes"], f"Vector {vec['name']} ruleCodes mismatch"
        assert out.trigger_kill_switch == exp["triggerKillSwitch"], f"Vector {vec['name']} ks mismatch"
        assert abs(out.adaptive_spread_mult - exp["adaptiveSpreadMult"]) < 1e-9, (
            f"Vector {vec['name']} spreadMult mismatch"
        )


def test_python_port_parity_mutation_threshold_detects_mismatch() -> None:
    bundle = json.loads(GOLDEN_VECTORS_PATH.read_text(encoding="utf-8"))
    cfg = load_quant_config()
    stale_edge = next(v for v in bundle["vectors"] if v["name"] == "stale_quote_boundary_pass")
    mutated_policy = _build_policy_from_overrides({"maxQuoteAgeMs": 499.0})
    f = stale_edge["fill"]
    out = evaluate_fill_python_port(
        PortFillInput(
            symbol=str(f["symbol"]),
            side=str(f["side"]),
            fill_price=float(f["fill_price"]),
            quantity=int(f["quantity"]),
            mid_price_at_fill=float(f["mid_price_at_fill"]),
            counterparty_type=str(f["counterparty_type"]),
            quote_age_ms=float(f["quote_age_ms"]),
            ts_ms=int(f["ts_ms"]),
        ),
        policy=mutated_policy,
        positions={},
        instruments=cfg.instruments,
        halted=False,
        blackout_active=False,
        total_equity_pnl=0.0,
        peak_equity_pnl=0.0,
        rolling_toxic_fill_rate=0.0,
        settled_sample_count=0,
    )
    assert out.allowed is False
    assert "STALE_QUOTE_TTL" in out.rule_codes
    assert stale_edge["expected"]["allowed"] is True


def test_e2e_5_seeds_x_2_regimes_match_real_typescript_gateway() -> None:
    traces = export_parity_traces(
        seeds=(1001, 1002, 1003, 1004, 1005),
        regimes=("jump_flash_crash", "latency_attack"),
        num_ticks=80,
    )
    total_events = sum(len(ep["events"]) for ep in traces["episodes"])
    assert total_events > 50

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tmp:
        json.dump(traces, tmp)
        tmp_path = tmp.name

    try:
        proc = subprocess.run(
            ["node", str(ROOT_DIR / "scripts" / "verify_parity_e2e.mjs"), tmp_path],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"E2E parity failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
        summary = json.loads(proc.stdout)
        assert summary["checkedOrders"] == total_events
        assert summary["mismatches"] == []
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_max_toxic_fill_rate_is_label_free_and_matches_ts_gateway() -> None:
    """Verifies P0-002 parity: MAX_TOXIC_FILL_RATE triggers no global kill switch,
    blocks non-risk-reducing fills regardless of counterparty_type (PREDATOR, NOISE_FLOW, or empty),
    allows risk-reducing unwinds, and fails closed on stale/missing toxicity telemetry."""
    bundle = json.loads(GOLDEN_VECTORS_PATH.read_text(encoding="utf-8"))
    cfg = load_quant_config()
    toxic_crit = next(v for v in bundle["vectors"] if v["name"] == "toxic_crit_predator_reject")

    assert toxic_crit["expected"]["allowed"] is False
    assert toxic_crit["expected"]["triggerKillSwitch"] is False
    assert toxic_crit["expected"]["ruleCodes"] == ["MAX_TOXIC_FILL_RATE"]

    policy = _build_policy_from_overrides(toxic_crit["policyOverrides"])
    f = toxic_crit["fill"]

    for cp in ("PREDATOR", "NOISE_FLOW", ""):
        out = evaluate_fill_python_port(
            PortFillInput(
                symbol=str(f["symbol"]),
                side=str(f["side"]),
                fill_price=float(f["fill_price"]),
                quantity=int(f["quantity"]),
                mid_price_at_fill=float(f["mid_price_at_fill"]),
                counterparty_type=cp,
                quote_age_ms=float(f["quote_age_ms"]),
                ts_ms=int(f["ts_ms"]),
            ),
            policy=policy,
            positions={},
            instruments=cfg.instruments,
            halted=False,
            blackout_active=False,
            total_equity_pnl=0.0,
            peak_equity_pnl=0.0,
            rolling_toxic_fill_rate=0.45,
            settled_sample_count=8,
        )
        assert out.allowed is False
        assert out.trigger_kill_switch is False
        assert out.adaptive_spread_mult == 2.6
        assert out.rule_codes == ("MAX_TOXIC_FILL_RATE",)

    # Unwinding inventory remains allowed even under critical toxicity
    out_unwind = evaluate_fill_python_port(
        PortFillInput(
            symbol="GOVT-10Y",
            side="SELL",
            fill_price=100.0,
            quantity=10,
            mid_price_at_fill=100.0,
            counterparty_type="",
            quote_age_ms=10.0,
            ts_ms=int(f["ts_ms"]),
        ),
        policy=policy,
        positions={
            "GOVT-10Y": PortPositionState(
                symbol="GOVT-10Y",
                inventory=20,
                avg_cost=100.0,
                realized_pnl=0.0,
                mtm_pnl=0.0,
                last_mid=100.0,
            )
        },
        instruments=cfg.instruments,
        halted=False,
        blackout_active=False,
        total_equity_pnl=0.0,
        peak_equity_pnl=0.0,
        rolling_toxic_fill_rate=0.50,
        settled_sample_count=10,
    )
    assert out_unwind.allowed is True
    assert out_unwind.adaptive_spread_mult == 2.6

    # Missing/stale telemetry cannot fail open
    out_stale = evaluate_fill_python_port(
        PortFillInput(
            symbol=str(f["symbol"]),
            side=str(f["side"]),
            fill_price=float(f["fill_price"]),
            quantity=int(f["quantity"]),
            mid_price_at_fill=float(f["mid_price_at_fill"]),
            counterparty_type="NOISE_FLOW",
            quote_age_ms=float(f["quote_age_ms"]),
            ts_ms=int(f["ts_ms"]),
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
        telemetry_stale=True,
    )
    assert out_stale.allowed is False
    assert out_stale.rule_codes == ("MAX_TOXIC_FILL_RATE",)


def test_python_port_separates_ingress_clock_skew_from_queue_wait() -> None:
    cfg = load_quant_config()
    bundle = json.loads(GOLDEN_VECTORS_PATH.read_text(encoding="utf-8"))
    baseline = next(v for v in bundle["vectors"] if v["name"] == "toxic_crit_predator_reject")
    policy = _build_policy_from_overrides(baseline["policyOverrides"])
    base_ts = 1_700_000_000_000

    # Ingress skew is 0ms even when post-lock gateway_now_ms lags by 650ms
    ok_queued = evaluate_fill_python_port(
        PortFillInput(
            symbol="GOVT-10Y",
            side="BUY",
            fill_price=100.0,
            quantity=5,
            mid_price_at_fill=100.0,
            counterparty_type="NOISE_FLOW",
            quote_age_ms=10.0,
            quote_issued_ts_ms=base_ts - 10,
            ts_ms=base_ts,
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
        ingress_now_ms=float(base_ts),
        gateway_now_ms=float(base_ts + 650),
    )
    assert ok_queued.allowed is True
    assert ok_queued.rule_codes == ()

    # Genuine +400ms skew at ingress rejects even when gateway_now_ms matches
    bad_skew = evaluate_fill_python_port(
        PortFillInput(
            symbol="GOVT-10Y",
            side="BUY",
            fill_price=100.0,
            quantity=5,
            mid_price_at_fill=100.0,
            counterparty_type="NOISE_FLOW",
            quote_age_ms=10.0,
            quote_issued_ts_ms=base_ts - 10 - 400,
            ts_ms=base_ts,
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
        ingress_now_ms=float(base_ts),
        gateway_now_ms=float(base_ts + 650),
    )
    assert bad_skew.allowed is False
    assert bad_skew.rule_codes[0] == "CLOCK_SKEW_EXCEEDED"
