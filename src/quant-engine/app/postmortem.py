from __future__ import annotations

from typing import Any, Dict, List


class PostMortemAnalyst:
    """
    Out-of-band quantitative root-cause attribution for adverse-selection & safety breaches.
    """

    async def analyze(self, summary: Dict[str, Any]) -> Dict[str, Any]:
        violations: List[Dict[str, Any]] = summary.get("recent_violations", [])
        regrets: List[Dict[str, Any]] = summary.get("recent_regrets", [])
        telemetry: Dict[str, Any] = summary.get("telemetry", {})
        chaos: Dict[str, Any] = summary.get("chaos", {})

        toxic_count = sum(1 for r in regrets if r.get("is_toxic_fill"))
        by_symbol: Dict[str, float] = {}
        for r in regrets:
            sym = str(r.get("symbol", "UNKNOWN"))
            by_symbol[sym] = by_symbol.get(sym, 0.0) + float(r.get("regret_pnl_500ms") or 0.0)

        worst_symbol = max(by_symbol.items(), key=lambda kv: kv[1])[0] if by_symbol else "N/A"
        toxic_rate = float(telemetry.get("toxicFillRate", telemetry.get("toxic_fill_rate", 0.0))) * 100.0
        latency = int(chaos.get("latency_ms", 0))

        causes: List[str] = []
        if latency >= 100:
            causes.append(
                f"Feed latency ({latency}ms) caused Avellaneda-Stoikov quotes to lag latent fair value, "
                "creating stale-quote sniping opportunities for the Predator."
            )
        if chaos.get("stale_quote_freeze"):
            causes.append("Stale-quote freeze halted inventory-skewed quote refreshes during market drift.")
        if float(chaos.get("vol_multiplier", 1.0)) > 1.5:
            causes.append("Elevated jump-diffusion volatility regime amplified adverse markout severity.")
        if not causes:
            causes.append("Baseline microstructure adverse selection from informed jump arrivals.")

        recommendations = [
            f"Widen half-spreads or tighten STALE_QUOTE_TTL on {worst_symbol} where regret concentrated.",
            "Keep Redis Stream consumer backpressure bounded and adaptive toxicity multiplier active.",
        ]

        return {
            "mode": "deterministic_quant_attribution",
            "report": (
                f"Regime Summary: Toxic Fill Rate = {toxic_rate:.1f}%, "
                f"Violations = {len(violations)}, Worst Asset = {worst_symbol}. "
                + " ".join(causes)
            ),
            "causes": causes,
            "recommendations": recommendations,
            "metrics": {
                "toxic_samples": toxic_count,
                "settled_samples": len(regrets),
                "worst_regret_symbol": worst_symbol,
                "violation_count": len(violations),
                "latency_ms": latency,
            },
        }
