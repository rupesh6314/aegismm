from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Sequence
import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[1]
QUANT_DIR = ROOT_DIR / "src" / "quant-engine"
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(QUANT_DIR) not in sys.path:
    sys.path.insert(0, str(QUANT_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from app.config import QuantConfig, load_quant_config
from app.phase3_strategy import Phase3AdaptiveStrategy
from app.regime_detector import MarketRegime
from app.strategy import MarketSnapshot
from app.strategy_bench import SHARPE_ANNUALIZATION
from run_phase2_strategy_validation import (
    REGIMES_12,
    _build_strategy_factories,
    generate_regime_path,
    run_validation_episode,
)


def _mean(xs: Sequence[float]) -> float:
    return float(sum(xs) / max(1, len(xs)))


def _std(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    mu = _mean(xs)
    return float(math.sqrt(sum((x - mu) ** 2 for x in xs) / (len(xs) - 1)))


def _cvar5(xs: Sequence[float]) -> float:
    if not xs:
        return 0.0
    k = max(1, round(0.05 * len(xs)))
    return float(sum(sorted(xs)[:k]) / k)


def _paired_ci_and_t(diffs: Sequence[float], seed: int = 42) -> Dict[str, float]:
    n = len(diffs)
    mu = _mean(diffs)
    sd = _std(diffs)
    t_stat = (mu / (sd / math.sqrt(n))) if (n > 1 and sd > 1e-12) else 0.0
    rng = np.random.default_rng(seed)
    arr = np.asarray(diffs, dtype=float)
    boots = np.empty(1000, dtype=float)
    for i in range(1000):
        idx = rng.integers(0, n, size=n)
        boots[i] = float(arr[idx].mean())
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return {
        "mean_diff": round(mu, 4),
        "std_diff": round(sd, 4),
        "t_stat": round(t_stat, 3),
        "ci95_lo": round(float(lo), 4),
        "ci95_hi": round(float(hi), 4),
    }


def evaluate_seed_group(
    cfg: QuantConfig,
    seeds: Sequence[int],
    label: str,
) -> Dict[str, Any]:
    p2_factory = _build_strategy_factories(cfg)[0][1]
    regimes_out: Dict[str, Any] = {}

    for r_idx, (reg, prm) in enumerate(REGIMES_12):
        p2_eps: List[Dict[str, Any]] = []
        p3_eps: List[Dict[str, Any]] = []
        hv_ticks = 0
        tot_ticks = 0

        for seed in seeds:
            path = generate_regime_path(r_idx, prm, seed, cfg)
            r2 = run_validation_episode(
                strategy_name="AegisMM",
                strategy=p2_factory(),
                path=path,
                cfg=cfg,
                guard_mode="aegis_full",
                enforce_kill_switch=True,
                adaptive_toxicity=True,
                shocks_dict=prm["shocks"],
            )

            class _CountingPhase3(Phase3AdaptiveStrategy):
                def on_market_data(self, snapshot: MarketSnapshot) -> None:
                    super().on_market_data(snapshot)
                    nonlocal hv_ticks, tot_ticks
                    dec = self._last_regime_dec.get(snapshot.symbol)
                    tot_ticks += 1
                    if dec is not None and dec.regime == MarketRegime.HIGH_VOLATILITY:
                        hv_ticks += 1

            s3 = _CountingPhase3(cfg, include_bond_analytics=False)
            r3 = run_validation_episode(
                strategy_name="AegisMM_Phase3",
                strategy=s3,
                path=path,
                cfg=cfg,
                guard_mode="aegis_full",
                enforce_kill_switch=True,
                adaptive_toxicity=False,
                shocks_dict=prm["shocks"],
            )
            p2_eps.append(r2)
            p3_eps.append(r3)

        def summarize(eps: List[Dict[str, Any]]) -> Dict[str, Any]:
            pnls = [e["total_pnl"] for e in eps]
            net1 = [e["net_pnl_fee_10bps"] for e in eps]
            net05 = [e["net_pnl_fee_05bps"] for e in eps]
            net20 = [e["net_pnl_fee_20bps"] for e in eps]
            dds = [e["max_drawdown"] for e in eps]
            return {
                "mean_pnl": round(_mean(pnls), 4),
                "std_pnl": round(_std(pnls), 4),
                "worst_seed_pnl": round(min(pnls), 4),
                "cvar5_pnl": round(_cvar5(pnls), 4),
                "net_05bps": round(_mean(net05), 4),
                "net_10bps": round(_mean(net1), 4),
                "net_20bps": round(_mean(net20), 4),
                "spread_capture": round(_mean([e["spread_capture"] for e in eps]), 4),
                "drift_pnl": round(_mean([e["drift_inventory_pnl"] for e in eps]), 4),
                "max_drawdown": round(_mean(dds), 4),
                "sharpe_scaled": round(_mean([e["sharpe_scaled"] for e in eps]), 4),
                "sharpe_raw_tick": round(_mean([e["sharpe_raw_tick"] for e in eps]), 4),
                "fill_count": round(_mean([e["fill_count"] for e in eps]), 2),
                "toxic_fill_rate_pct": round(100.0 * _mean([e["toxic_fill_rate"] for e in eps]), 2),
                "markout_500_bps": round(_mean([e["markout_500_bps"] for e in eps]), 4),
                "turnover": round(_mean([e["turnover"] for e in eps]), 2),
            }

        pnl_diffs = [b["total_pnl"] - a["total_pnl"] for a, b in zip(p2_eps, p3_eps)]
        net1_diffs = [b["net_pnl_fee_10bps"] - a["net_pnl_fee_10bps"] for a, b in zip(p2_eps, p3_eps)]
        dd_diffs = [b["max_drawdown"] - a["max_drawdown"] for a, b in zip(p2_eps, p3_eps)]

        regimes_out[reg] = {
            "phase2": summarize(p2_eps),
            "phase3": summarize(p3_eps),
            "phase3b_high_vol_rate_pct": round(100.0 * hv_ticks / max(1, tot_ticks), 2),
            "paired_pnl_diff": _paired_ci_and_t(pnl_diffs),
            "paired_net10bps_diff": _paired_ci_and_t(net1_diffs),
            "paired_dd_diff": _paired_ci_and_t(dd_diffs),
        }
        p2s = regimes_out[reg]["phase2"]
        p3s = regimes_out[reg]["phase3"]
        print(
            f"[{label}] {reg:24s} | HV={regimes_out[reg]['phase3b_high_vol_rate_pct']:5.2f}% | "
            f"P2 Net1={p2s['net_10bps']:+6.2f} DD={p2s['max_drawdown']:5.2f} Tox={p2s['toxic_fill_rate_pct']:4.1f}% | "
            f"P3 Net1={p3s['net_10bps']:+6.2f} DD={p3s['max_drawdown']:5.2f} Tox={p3s['toxic_fill_rate_pct']:4.1f}% "
            f"(dNet1 t={regimes_out[reg]['paired_net10bps_diff']['t_stat']:+.2f})",
            flush=True,
        )
    return regimes_out


def main() -> None:
    t0 = time.perf_counter()
    cfg = load_quant_config()
    dev_res = evaluate_seed_group(cfg, list(range(1, 21)), "dev_1..20")
    held_res = evaluate_seed_group(cfg, list(range(3001, 3021)), "held_3001..3020")

    for tag, res in (("dev_1..20", dev_res), ("held_3001..3020", held_res)):
        for normal_reg in ("calm", "normal_mean_reverting", "noise_flow_only"):
            hv_rate = float(res[normal_reg]["phase3b_high_vol_rate_pct"])
            if hv_rate >= 5.0:
                raise RuntimeError(
                    f"Gate failed ({tag}/{normal_reg}): HIGH_VOLATILITY false-positive {hv_rate}% >= 5.0%"
                )

    out_path = ROOT_DIR / "bench" / "phase3_validation.json"
    out_path.write_text(
        json.dumps(
            {
                "configHash": cfg.config_hash,
                "sharpeAnnualizationFactor": SHARPE_ANNUALIZATION,
                "elapsedSec": round(time.perf_counter() - t0, 2),
                "dev_1_20": dev_res,
                "held_3001_3020": held_res,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Wrote {out_path} cleanly in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    main()
