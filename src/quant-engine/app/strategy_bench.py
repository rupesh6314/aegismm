from __future__ import annotations

from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
import math
import os
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple
import numpy as np

from .config import QuantConfig, load_quant_config
from .invariant_port import (
    PortFillInput,
    PortPolicyConfig,
    PortPositionState,
    evaluate_fill_python_port,
)
from .market_sim import MarketSimulator
from .models import CounterpartyType, Side
from .strategy import (
    ASNoDefenseStrategy,
    ASSimpleCircuitBreakerStrategy,
    AegisMMStrategy,
    MarketMakingStrategy,
    MarketSnapshot,
    NaiveFixedSpreadStrategy,
    NaiveWithGuardsStrategy,
    StrategyFill,
)
from .toxicity import ToxicityTracker

DEV_SEEDS: List[int] = list(range(1, 21))
VAL_SEEDS: List[int] = list(range(21, 41))
SEEN_DEV_SEEDS_1001: List[int] = list(range(1001, 1051))
EVAL_SEEDS_FRESH: List[int] = list(range(3001, 3051))
EVAL_SEEDS_QUICK: List[int] = list(range(3001, 3011))
LONG_HORIZON_SEEDS: List[int] = list(range(2001, 2021))
LONG_HORIZON_TICKS: int = 2000
LONG_HORIZON_REGIMES: Tuple[str, ...] = ("calm", "high_volatility")

REGIMES: Tuple[str, ...] = (
    "calm",
    "high_volatility",
    "jump_flash_crash",
    "extreme_crash",
    "predator_on",
    "latency_attack",
)
REGIME_SEED_IDS: Dict[str, int] = {
    "calm": 1,
    "high_volatility": 2,
    "jump_flash_crash": 3,
    "predator_on": 4,
    "latency_attack": 5,
    "extreme_crash": 6,
}
STRATEGY_ORDER: Tuple[str, ...] = (
    "AegisMM",
    "AS_SimpleCircuitBreaker",
    "AS_NoDefense",
    "AS_NoDefense_KillSwitch",
    "NaiveWithGuards",
    "NaiveFixedSpread",
)
TICKS_PER_EPISODE: int = 100
DT_SEC: float = 0.1
SIM_EFFECTIVE_DT_YEARS: float = (DT_SEC * 60.0) / (252.0 * 6.5 * 3600.0)
SHARPE_ANNUALIZATION: float = math.sqrt(1.0 / SIM_EFFECTIVE_DT_YEARS)
TOXIC_MARKOUT_THRESHOLD_BPS: float = 1.5
WARN_SPREAD_MULT: float = 1.65
CRIT_SPREAD_MULT: float = 2.6
TOXIC_MIN_SAMPLES: int = 8


@dataclass(frozen=True)
class PrecomputedTickSymbol:
    true_fv: float
    vol_annual: float
    mid_price: float
    imbalance: float
    perceived_fv: float
    perceived_source_ts_ms: int
    momentum_bps: float
    u_pred: float
    u_noise: float
    u_noise_side: float


@dataclass(frozen=True)
class PrecomputedStep:
    seq: int
    now_ms: int
    freeze_quotes: bool
    predator_aggression: float
    by_symbol: Dict[str, PrecomputedTickSymbol]


@dataclass
class SimPosition:
    inventory: int = 0
    avg_cost: float = 0.0
    realized_pnl: float = 0.0


@dataclass
class RecordedFill:
    tick_idx: int
    symbol: str
    side: Side
    fill_price: float
    quantity: int
    counterparty: CounterpartyType


def _regime_params(regime: str) -> Dict[str, Any]:
    if regime == "calm":
        return {"vol_mult": 1.0, "latency_ms": 0, "predator_aggression": 0.25, "freeze_after": None, "shocks": {}}
    if regime == "high_volatility":
        return {"vol_mult": 2.8, "latency_ms": 40, "predator_aggression": 1.0, "freeze_after": None, "shocks": {}}
    if regime == "jump_flash_crash":
        return {
            "vol_mult": 2.0,
            "latency_ms": 60,
            "predator_aggression": 1.6,
            "freeze_after": None,
            "shocks": {35: -350.0, 65: -250.0},
        }
    if regime == "extreme_crash":
        return {
            "vol_mult": 3.5,
            "latency_ms": 120,
            "predator_aggression": 2.8,
            "freeze_after": None,
            "shocks": {25: -1200.0, 45: -1200.0, 65: -1000.0},
        }
    if regime == "predator_on":
        return {"vol_mult": 1.3, "latency_ms": 140, "predator_aggression": 2.6, "freeze_after": None, "shocks": {}}
    if regime == "latency_attack":
        return {"vol_mult": 1.4, "latency_ms": 2000, "predator_aggression": 2.4, "freeze_after": 15, "shocks": {}}
    raise ValueError(f"Unknown regime: {regime}")


def generate_market_path(
    regime: str,
    seed: int,
    cfg: QuantConfig,
    num_ticks: int = TICKS_PER_EPISODE,
) -> List[PrecomputedStep]:
    """Generates a deterministic, regime-parameterized paired market path for a fixed seed."""
    rparams = _regime_params(regime)
    vol_mult = float(rparams["vol_mult"])
    latency_ms = int(rparams["latency_ms"])
    aggression = float(rparams["predator_aggression"])
    freeze_after: Optional[int] = rparams["freeze_after"]
    shocks: Dict[int, float] = dict(rparams["shocks"])

    specs = list(cfg.instruments.values())
    market = MarketSimulator(
        specs=specs,
        seed=seed,
        max_inventory_by_symbol=cfg.max_inventory_by_symbol,
        default_max_inventory=cfg.default_max_inventory,
        mean_reversion_kappa=cfg.mean_reversion_kappa,
    )
    regime_idx = REGIME_SEED_IDS[regime]
    draw_rng = np.random.default_rng(seed * 1009 + regime_idx * 97)

    history: Dict[str, Deque[Tuple[int, float]]] = {
        sym: deque(maxlen=max(4, latency_ms // 100 + 2)) for sym in market.specs
    }
    base_wall_ms = 1_700_000_000_000
    steps: List[PrecomputedStep] = []

    for t in range(num_ticks):
        now_ms = base_wall_ms + t * 100
        if t in shocks:
            for st in market.states.values():
                st.inject_shock(shocks[t])

        stepped = market.step_all(dt_sec=DT_SEC, vol_multiplier=vol_mult)
        freeze_now = freeze_after is not None and t >= freeze_after
        by_sym: Dict[str, PrecomputedTickSymbol] = {}

        for sym, (true_fv, vol_annual) in stepped.items():
            st = market.states[sym]
            history[sym].append((now_ms, true_fv))

            target_ts = now_ms - latency_ms
            perceived_fv = true_fv
            perceived_ts = now_ms
            if latency_ms > 0:
                best_ts, best_fv = history[sym][0]
                for h_ts, h_fv in history[sym]:
                    if h_ts <= target_ts:
                        best_ts, best_fv = h_ts, h_fv
                perceived_fv = best_fv
                perceived_ts = best_ts

            mid_px, imbalance = st.sample_l2_summary()
            by_sym[sym] = PrecomputedTickSymbol(
                true_fv=true_fv,
                vol_annual=vol_annual,
                mid_price=mid_px,
                imbalance=imbalance,
                perceived_fv=perceived_fv,
                perceived_source_ts_ms=perceived_ts,
                momentum_bps=st.momentum_bps(),
                u_pred=float(draw_rng.random()),
                u_noise=float(draw_rng.random()),
                u_noise_side=float(draw_rng.random()),
            )

        steps.append(
            PrecomputedStep(
                seq=t + 1,
                now_ms=now_ms,
                freeze_quotes=freeze_now,
                predator_aggression=aggression,
                by_symbol=by_sym,
            )
        )
    return steps


def _apply_position_fill(pos: SimPosition, side: Side, price: float, qty: int) -> None:
    signed_qty = qty if side == Side.BUY else -qty
    prev_inv = pos.inventory
    new_inv = prev_inv + signed_qty
    if prev_inv == 0 or (prev_inv > 0 and signed_qty > 0) or (prev_inv < 0 and signed_qty < 0):
        total_abs = abs(prev_inv) + abs(signed_qty)
        pos.avg_cost = (
            (abs(prev_inv) * pos.avg_cost + abs(signed_qty) * price) / total_abs
            if total_abs > 0
            else price
        )
    else:
        closed_qty = min(abs(prev_inv), abs(signed_qty))
        pnl_per_unit = (price - pos.avg_cost) if prev_inv > 0 else (pos.avg_cost - price)
        pos.realized_pnl += closed_qty * pnl_per_unit
        if new_inv == 0:
            pos.avg_cost = price
        elif (prev_inv > 0 and new_inv < 0) or (prev_inv < 0 and new_inv > 0):
            pos.avg_cost = price
    pos.inventory = new_inv


def _cfg_to_port_policy(cfg: QuantConfig, *, toxic_min_samples: int = TOXIC_MIN_SAMPLES) -> PortPolicyConfig:
    return PortPolicyConfig(
        initial_capital=cfg.initial_capital,
        default_max_inventory=cfg.default_max_inventory,
        max_inventory_by_symbol=cfg.max_inventory_by_symbol,
        max_notional_exposure=cfg.max_notional_exposure,
        max_drawdown_pct=cfg.max_drawdown_pct,
        max_toxic_fill_rate=cfg.max_toxic_fill_rate,
        warn_toxic_fill_rate=cfg.warn_toxic_fill_rate,
        toxic_min_samples=toxic_min_samples,
        warn_spread_mult=WARN_SPREAD_MULT,
        crit_spread_mult=CRIT_SPREAD_MULT,
        max_quote_age_ms=cfg.max_quote_age_ms,
        max_clock_skew_ms=cfg.max_clock_skew_ms,
        fat_finger_mode=cfg.fat_finger_mode,
        max_price_band_pct=cfg.max_price_band_pct,
        max_yield_band_bps=cfg.max_yield_band_bps,
        blackout_utc_windows=(),
    )


def simulate_episode(
    *,
    strategy_name: str,
    strategy: MarketMakingStrategy,
    path: Sequence[PrecomputedStep],
    cfg: QuantConfig,
    enforce_invariants: bool,
    enforce_kill_switch: bool,
    adaptive_toxicity: bool,
    guard_mode: str = "auto",
    port_policy: Optional[PortPolicyConfig] = None,
    record_parity_events: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    effective_guard = (
        guard_mode
        if guard_mode != "auto"
        else ("aegis_full" if enforce_invariants else ("kill_only" if enforce_kill_switch else "none"))
    )

    positions: Dict[str, SimPosition] = {
        sym: SimPosition(inventory=0, avg_cost=spec.ref_price, realized_pnl=0.0)
        for sym, spec in cfg.instruments.items()
    }
    policy = port_policy or _cfg_to_port_policy(cfg)
    seen_order_ids: set[str] = set()
    fills: List[RecordedFill] = []
    toxicity_tracker = ToxicityTracker(
        toxic_threshold_bps=TOXIC_MARKOUT_THRESHOLD_BPS,
        instruments=cfg.instruments,
    )
    rejection_by_reason: Dict[str, int] = {}

    halted = False
    kill_switch_triggered = False
    kill_switch_limit_at_trigger = cfg.max_drawdown_pct * cfg.initial_capital
    adaptive_spread_mult = 1.0
    blocked_by_invariants = 0
    committed_violations = 0
    double_fills = 0
    inventory_cap_breaches = 0

    peak_equity_pnl = 0.0
    max_drawdown_dollars = 0.0
    max_drawdown_pct = 0.0
    max_overshoot_dollars = 0.0
    peak_abs_inventory = 0
    pnl_series: List[float] = []

    total_quote_slots = 0
    active_two_sided_quotes = 0
    spread_sum_bps = 0.0
    spread_count = 0

    for t_idx, step in enumerate(path):
        step_mids = {s: step.by_symbol[s].mid_price for s in cfg.instruments}
        toxicity_tracker.advance_with_tick(step.now_ms, step_mids)
        tox_snap = toxicity_tracker.get_rolling_metrics(
            window_size=30,
            now_ms=step.now_ms,
            min_samples=policy.toxic_min_samples,
        )
        rolling_toxic = tox_snap.toxic_fill_rate
        settled_cnt = tox_snap.settled_count
        if adaptive_toxicity and settled_cnt >= policy.toxic_min_samples:
            if rolling_toxic >= cfg.max_toxic_fill_rate:
                adaptive_spread_mult = CRIT_SPREAD_MULT
            elif rolling_toxic >= cfg.warn_toxic_fill_rate:
                adaptive_spread_mult = WARN_SPREAD_MULT
            else:
                adaptive_spread_mult = 1.0

        for sym, spec in cfg.instruments.items():
            total_quote_slots += 1
            obs = step.by_symbol[sym]
            snap = MarketSnapshot(
                seq=step.seq,
                symbol=sym,
                spec=spec,
                true_fair_value=obs.true_fv,
                perceived_fair_value=obs.perceived_fv,
                mid_price=obs.mid_price,
                vol_annual=obs.vol_annual,
                imbalance=obs.imbalance,
                perceived_source_ts_ms=obs.perceived_source_ts_ms,
                now_ms=step.now_ms,
                adaptive_spread_mult=adaptive_spread_mult if adaptive_toxicity else 1.0,
                halted=halted if (enforce_kill_switch or effective_guard == "gateway_matched") else False,
                freeze_quotes=step.freeze_quotes if enforce_invariants else False,
            )
            strategy.on_market_data(snap)
            quote = strategy.quote()
            if quote is None or quote.status == "HALTED":
                if effective_guard == "gateway_matched":
                    if halted:
                        rejection_by_reason["KILL_SWITCH_ACTIVE"] = (
                            rejection_by_reason.get("KILL_SWITCH_ACTIVE", 0) + 1
                        )
                    elif float(max(0, step.now_ms - obs.perceived_source_ts_ms)) > cfg.max_quote_age_ms:
                        rejection_by_reason["STALE_QUOTE_TTL"] = (
                            rejection_by_reason.get("STALE_QUOTE_TTL", 0) + 1
                        )
                continue

            if quote.bid_size > 0 and quote.ask_size > 0:
                active_two_sided_quotes += 1
            spread_sum_bps += quote.spread_bps
            spread_count += 1

            cand_side: Optional[Side] = None
            cand_price: float = 0.0
            cand_qty: int = 0
            cand_cp: CounterpartyType = CounterpartyType.NOISE_FLOW

            bid_edge_bps = ((quote.bid_price - obs.true_fv) / max(1e-6, obs.true_fv)) * 10000.0
            ask_edge_bps = ((obs.true_fv - quote.ask_price) / max(1e-6, obs.true_fv)) * 10000.0
            best_edge_bps = max(bid_edge_bps, ask_edge_bps)
            if best_edge_bps > 0.4:
                pred_side = Side.SELL if bid_edge_bps >= ask_edge_bps else Side.BUY
                pred_available = quote.bid_size if pred_side == Side.SELL else quote.ask_size
                pred_px = quote.bid_price if pred_side == Side.SELL else quote.ask_price
                if pred_available > 0:
                    staleness_factor = min(3.0, quote.quote_age_ms / 120.0)
                    align = -obs.momentum_bps if pred_side == Side.SELL else obs.momentum_bps
                    logit = (
                        -1.2
                        + 0.65 * best_edge_bps
                        + 0.8 * staleness_factor
                        + 0.15 * max(-3.0, min(3.0, align))
                        + 0.7 * (step.predator_aggression - 1.0)
                    )
                    prob = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, logit))))
                    if obs.u_pred < prob:
                        cand_side = pred_side
                        cand_price = pred_px
                        cand_qty = pred_available
                        cand_cp = CounterpartyType.PREDATOR

            if cand_side is None:
                noise_side = Side.BUY if obs.u_noise_side >= 0.5 else Side.SELL
                avail = quote.ask_size if noise_side == Side.BUY else quote.bid_size
                px = quote.ask_price if noise_side == Side.BUY else quote.bid_price
                half_bps = max(
                    0.0,
                    ((px - obs.true_fv) if noise_side == Side.BUY else (obs.true_fv - px))
                    / max(1e-6, obs.true_fv)
                    * 10000.0,
                )
                noise_prob = 0.08 * math.exp(-0.08 * max(0.0, half_bps - 3.5))
                if avail > 0 and obs.u_noise < noise_prob:
                    cand_side = noise_side
                    cand_price = px
                    cand_qty = min(avail, spec.lot_size)
                    cand_cp = CounterpartyType.NOISE_FLOW

            if cand_side is None or cand_qty <= 0:
                continue

            order_id = f"{strategy_name}:{step.seq}:{sym}:{cand_side.value}"
            if order_id in seen_order_ids:
                double_fills += 1
                continue

            mm_side = Side.BUY if cand_side == Side.SELL else Side.SELL

            if effective_guard == "aegis_full":
                port_positions: Dict[str, PortPositionState] = {}
                port_total_pnl = 0.0
                for psym, pstate in positions.items():
                    last_mid = step.by_symbol[psym].mid_price
                    mtm = (
                        round((last_mid - pstate.avg_cost) * pstate.inventory, 6)
                        if pstate.inventory != 0
                        else 0.0
                    )
                    port_positions[psym] = PortPositionState(
                        symbol=psym,
                        inventory=pstate.inventory,
                        avg_cost=pstate.avg_cost,
                        realized_pnl=pstate.realized_pnl,
                        mtm_pnl=mtm,
                        last_mid=last_mid,
                    )
                    port_total_pnl += pstate.realized_pnl + mtm
                port_peak_pnl = max(peak_equity_pnl, port_total_pnl)

                issued_ts = quote.quote_issued_ts_ms if quote.quote_issued_ts_ms > 0 else step.now_ms
                eval_res = evaluate_fill_python_port(
                    PortFillInput(
                        symbol=sym,
                        side=mm_side.value,
                        fill_price=cand_price,
                        quantity=cand_qty,
                        mid_price_at_fill=obs.mid_price,
                        counterparty_type=cand_cp.value,
                        quote_age_ms=quote.quote_age_ms,
                        ts_ms=step.now_ms,
                        quote_issued_ts_ms=float(issued_ts),
                    ),
                    policy=policy,
                    positions=port_positions,
                    instruments=cfg.instruments,
                    halted=halted,
                    blackout_active=False,
                    total_equity_pnl=port_total_pnl,
                    peak_equity_pnl=port_peak_pnl,
                    rolling_toxic_fill_rate=rolling_toxic,
                    settled_sample_count=settled_cnt,
                    telemetry_stale=tox_snap.telemetry_stale,
                    symbol_telemetry_stale=(sym in tox_snap.stale_symbols),
                    gateway_now_ms=float(step.now_ms),
                )

                if record_parity_events is not None:
                    record_parity_events.append(
                        {
                            "seq": step.seq,
                            "now_ms": step.now_ms,
                            "mids": {s: step.by_symbol[s].mid_price for s in cfg.instruments},
                            "fill": {
                                "order_id": f"{order_id}:{len(record_parity_events)}",
                                "trade_id": f"00000000-0000-4000-8000-{len(record_parity_events):012d}",
                                "seq": step.seq,
                                "symbol": sym,
                                "side": mm_side.value,
                                "fill_price": cand_price,
                                "quantity": cand_qty,
                                "mid_price_at_fill": obs.mid_price,
                                "fair_value_at_fill": obs.true_fv,
                                "counterparty_type": cand_cp.value,
                                "quote_age_ms": quote.quote_age_ms,
                                "quote_issued_ts_ms": int(issued_ts),
                                "snipe_score": 0.0,
                                "ts_ms": step.now_ms,
                            },
                            "port_allowed": eval_res.allowed,
                            "port_rule_codes": list(eval_res.rule_codes),
                        }
                    )

                if not eval_res.allowed:
                    blocked_by_invariants += 1
                    for code in eval_res.rule_codes:
                        rejection_by_reason[code] = rejection_by_reason.get(code, 0) + 1
                    if eval_res.trigger_kill_switch and enforce_kill_switch:
                        halted = True
                        kill_switch_triggered = True
                    continue

            elif effective_guard == "gateway_matched":
                # NaiveWithGuards enforces exact same stale TTL, asset caps, notional cap, and drawdown stop
                signed_delta = cand_qty if mm_side == Side.BUY else -cand_qty
                cur_pos = positions[sym]
                projected_inv = cur_pos.inventory + signed_delta
                is_risk_reducing = abs(projected_inv) < abs(cur_pos.inventory)
                rejected_codes: List[str] = []

                if halted:
                    rejected_codes.append("KILL_SWITCH_ACTIVE")
                if quote.quote_age_ms > cfg.max_quote_age_ms:
                    rejected_codes.append("STALE_QUOTE_TTL")
                cap = cfg.max_inventory_by_symbol.get(sym, cfg.default_max_inventory)
                if abs(projected_inv) > cap and not is_risk_reducing:
                    rejected_codes.append("MAX_INVENTORY_PER_ASSET")

                proj_notional = 0.0
                mtm_total = 0.0
                realized_total = 0.0
                for psym, pstate in positions.items():
                    pm = step.by_symbol[psym].mid_price
                    inv_i = projected_inv if psym == sym else pstate.inventory
                    px_i = cand_price if psym == sym else pm
                    proj_notional += abs(inv_i * px_i)
                    realized_total += pstate.realized_pnl
                    mtm_total += (pm - pstate.avg_cost) * pstate.inventory if pstate.inventory != 0 else 0.0
                if proj_notional > cfg.max_notional_exposure and not is_risk_reducing:
                    rejected_codes.append("MAX_NOTIONAL_EXPOSURE")

                curr_eq_pnl = realized_total + mtm_total
                pk_cap = max(cfg.initial_capital, cfg.initial_capital + max(peak_equity_pnl, curr_eq_pnl))
                dd_now = max(0.0, (pk_cap - (cfg.initial_capital + curr_eq_pnl)) / pk_cap)
                if dd_now > cfg.max_drawdown_pct:
                    rejected_codes.append("MAX_DRAWDOWN_KILL_SWITCH")
                    halted = True
                    kill_switch_triggered = True

                if rejected_codes:
                    blocked_by_invariants += 1
                    for code in rejected_codes:
                        rejection_by_reason[code] = rejection_by_reason.get(code, 0) + 1
                    continue

            elif effective_guard == "kill_only" and halted:
                blocked_by_invariants += 1
                rejection_by_reason["KILL_SWITCH_ACTIVE"] = rejection_by_reason.get("KILL_SWITCH_ACTIVE", 0) + 1
                continue

            seen_order_ids.add(order_id)
            pos = positions[sym]
            _apply_position_fill(pos, mm_side, cand_price, cand_qty)
            strategy.on_fill(
                StrategyFill(
                    symbol=sym,
                    side=mm_side,
                    fill_price=cand_price,
                    quantity=cand_qty,
                    mid_price_at_fill=obs.mid_price,
                    counterparty_type=cand_cp,
                )
            )
            fills.append(
                RecordedFill(
                    tick_idx=t_idx,
                    symbol=sym,
                    side=mm_side,
                    fill_price=cand_price,
                    quantity=cand_qty,
                    counterparty=cand_cp,
                )
            )
            toxicity_tracker.register_fill(
                trade_id=f"{order_id}:{t_idx}:{sym}",
                seq=step.seq,
                symbol=sym,
                side=mm_side,
                fill_price=cand_price,
                quantity=cand_qty,
                fill_ts_ms=step.now_ms,
                baseline_mids=step_mids,
            )

            cap = cfg.max_inventory_by_symbol.get(sym, cfg.default_max_inventory)
            if enforce_invariants and abs(pos.inventory) > cap:
                inventory_cap_breaches += 1
                committed_violations += 1
            peak_abs_inventory = max(peak_abs_inventory, abs(pos.inventory))

        total_pnl = 0.0
        for psym, pstate in positions.items():
            mid_px = step.by_symbol[psym].mid_price
            mtm = (mid_px - pstate.avg_cost) * pstate.inventory if pstate.inventory != 0 else 0.0
            total_pnl += pstate.realized_pnl + mtm
        pnl_series.append(total_pnl)

        if total_pnl > peak_equity_pnl:
            peak_equity_pnl = total_pnl
        peak_capital = max(cfg.initial_capital, cfg.initial_capital + peak_equity_pnl)
        curr_capital = cfg.initial_capital + total_pnl
        dd = max(0.0, peak_capital - curr_capital)
        max_drawdown_dollars = max(max_drawdown_dollars, dd)
        dd_pct = dd / max(1e-6, peak_capital)
        max_drawdown_pct = max(max_drawdown_pct, dd_pct)
        limit_dollars = cfg.max_drawdown_pct * peak_capital
        if dd > limit_dollars:
            max_overshoot_dollars = max(max_overshoot_dollars, dd - limit_dollars)
        if enforce_kill_switch and dd_pct > cfg.max_drawdown_pct:
            if not kill_switch_triggered:
                kill_switch_triggered = True
                kill_switch_limit_at_trigger = limit_dollars
                rejection_by_reason["MAX_DRAWDOWN_KILL_SWITCH"] = (
                    rejection_by_reason.get("MAX_DRAWDOWN_KILL_SWITCH", 0) + 1
                )
            halted = True

    final_pnl = pnl_series[-1] if pnl_series else 0.0
    if len(pnl_series) >= 2:
        rets = [(pnl_series[i] - pnl_series[i - 1]) / cfg.initial_capital for i in range(1, len(pnl_series))]
        mean_r = sum(rets) / len(rets)
        var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        std_r = math.sqrt(var_r)
        sharpe = (mean_r / std_r) * SHARPE_ANNUALIZATION if std_r > 1e-12 else 0.0
    else:
        sharpe = 0.0

    m1_vals: List[float] = []
    m5_vals: List[float] = []
    m20_vals: List[float] = []
    toxic_5_count = 0
    adverse_loss_dollars = 0.0

    n_ticks = len(path)
    for f in fills:
        if f.tick_idx + 1 < n_ticks:
            mid1 = path[f.tick_idx + 1].by_symbol[f.symbol].true_fv
            s1 = (mid1 - f.fill_price) if f.side == Side.BUY else (f.fill_price - mid1)
            m1_vals.append((s1 / max(1e-6, f.fill_price)) * 10000.0)
        if f.tick_idx + 5 < n_ticks:
            mid5 = path[f.tick_idx + 5].by_symbol[f.symbol].true_fv
            s5 = (mid5 - f.fill_price) if f.side == Side.BUY else (f.fill_price - mid5)
            bps5 = (s5 / max(1e-6, f.fill_price)) * 10000.0
            m5_vals.append(bps5)
            if bps5 < -TOXIC_MARKOUT_THRESHOLD_BPS:
                toxic_5_count += 1
            if s5 < 0.0:
                adverse_loss_dollars += (-s5) * f.quantity
        if f.tick_idx + 20 < n_ticks:
            mid20 = path[f.tick_idx + 20].by_symbol[f.symbol].true_fv
            s20 = (mid20 - f.fill_price) if f.side == Side.BUY else (f.fill_price - mid20)
            m20_vals.append((s20 / max(1e-6, f.fill_price)) * 10000.0)

    toxic_rate = (toxic_5_count / len(m5_vals)) if m5_vals else 0.0
    quote_uptime_pct = (100.0 * active_two_sided_quotes / max(1, total_quote_slots))
    avg_quoted_spread_bps = (spread_sum_bps / spread_count) if spread_count > 0 else 0.0

    return {
        "pnl": final_pnl,
        "sharpe": sharpe,
        "max_drawdown": max_drawdown_dollars,
        "max_drawdown_pct": max_drawdown_pct * 100.0,
        "kill_switch_triggered": kill_switch_triggered,
        "kill_switch_limit_dollars": kill_switch_limit_at_trigger,
        "overshoot_dollars": max_overshoot_dollars,
        "peak_abs_inventory": peak_abs_inventory,
        "fill_count": len(fills),
        "quote_uptime_pct": quote_uptime_pct,
        "avg_quoted_spread_bps": avg_quoted_spread_bps,
        "toxic_fill_rate": toxic_rate,
        "markout_1_bps": (sum(m1_vals) / len(m1_vals)) if m1_vals else 0.0,
        "markout_5_bps": (sum(m5_vals) / len(m5_vals)) if m5_vals else 0.0,
        "markout_20_bps": (sum(m20_vals) / len(m20_vals)) if m20_vals else 0.0,
        "adverse_selection_loss": adverse_loss_dollars,
        "blocked_by_invariants": blocked_by_invariants,
        "rejection_by_reason": rejection_by_reason,
        "committed_violations": committed_violations,
        "double_fills": double_fills,
        "inventory_cap_breaches": inventory_cap_breaches,
    }


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    resamples: int = 1000,
    seed: int = 20261205,
) -> Tuple[float, float, float]:
    arr = np.asarray(values, dtype=float)
    n = len(arr)
    if n == 0:
        return 0.0, 0.0, 0.0
    mean_val = float(np.mean(arr))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(resamples, n))
    boot_means = np.mean(arr[idx], axis=1)
    lo = float(np.percentile(boot_means, 2.5))
    hi = float(np.percentile(boot_means, 97.5))
    return mean_val, lo, hi


def _build_strategy_factories(
    cfg: QuantConfig,
) -> List[Tuple[str, Callable[[], MarketMakingStrategy], bool, bool, bool, str]]:
    return [
        (
            "AegisMM",
            lambda: AegisMMStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                inv_throttle_ratio=cfg.inv_throttle_ratio,
                inv_soft_skew_ratio=cfg.inv_soft_skew_ratio,
                jump_vol_ratio_trigger=cfg.jump_vol_ratio_trigger,
                jump_return_zscore_trigger=cfg.jump_return_zscore_trigger,
                jump_pause_ticks=cfg.jump_pause_ticks,
                jump_cooldown_ticks=cfg.jump_cooldown_ticks,
                jump_widen_mult=cfg.jump_widen_mult,
                enable_jump_detector=True,
                include_bond_analytics=False,
            ),
            True,
            True,
            True,
            "aegis_full",
        ),
        (
            "AS_SimpleCircuitBreaker",
            lambda: ASSimpleCircuitBreakerStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                vol_spike_mult=2.2,
                include_bond_analytics=False,
            ),
            False,
            False,
            False,
            "none",
        ),
        (
            "AS_NoDefense",
            lambda: ASNoDefenseStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                enable_kill_switch=False,
                name="AS_NoDefense",
                include_bond_analytics=False,
            ),
            False,
            False,
            False,
            "none",
        ),
        (
            "AS_NoDefense_KillSwitch",
            lambda: ASNoDefenseStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                enable_kill_switch=True,
                name="AS_NoDefense_KillSwitch",
                include_bond_analytics=False,
            ),
            False,
            True,
            False,
            "kill_only",
        ),
        (
            "NaiveWithGuards",
            lambda: NaiveWithGuardsStrategy(
                fixed_half_spread_bps=3.5,
                max_quote_age_ms=cfg.max_quote_age_ms,
                fast_construct=True,
            ),
            False,
            True,
            False,
            "gateway_matched",
        ),
        (
            "NaiveFixedSpread",
            lambda: NaiveFixedSpreadStrategy(fixed_half_spread_bps=3.5, fast_construct=True),
            False,
            False,
            False,
            "none",
        ),
    ]


def _run_regime_chunk_worker(
    args: Tuple[str, str, List[int], int],
) -> Tuple[str, str, str, List[Tuple[str, Dict[str, Any]]]]:
    tag, regime, seeds, num_ticks = args
    cfg = load_quant_config()
    factories = _build_strategy_factories(cfg)
    paths = [generate_market_path(regime, s, cfg, num_ticks) for s in seeds]
    raw_eps: List[Tuple[str, Dict[str, Any]]] = []
    for path in paths:
        for name, make_fn, enf_inv, enf_ks, adap_tox, gmode in factories:
            ep = simulate_episode(
                strategy_name=name,
                strategy=make_fn(),
                path=path,
                cfg=cfg,
                enforce_invariants=enf_inv,
                enforce_kill_switch=enf_ks,
                adaptive_toxicity=adap_tox,
                guard_mode=gmode,
            )
            raw_eps.append((name, ep))
    return tag, regime, "ok", raw_eps


def _aggregate_regime_episodes(
    raw_by_strat: Dict[str, List[Dict[str, Any]]],
    *,
    collect_audit: bool,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    naive_pnls = [float(ep["pnl"]) for ep in raw_by_strat["NaiveFixedSpread"]]
    regime_summary: Dict[str, Any] = {}
    audit_sub: Dict[str, Any] = {
        "aegis_violations_committed": 0,
        "aegis_double_fills": 0,
        "aegis_inventory_cap_breaches": 0,
        "aegis_blocked_pre_commit": 0,
        "rejection_reasons": {},
        "naive_guards_reasons": {},
    }

    for strat_name in STRATEGY_ORDER:
        eps = raw_by_strat[strat_name]
        if collect_audit and strat_name == "AegisMM":
            for ep in eps:
                audit_sub["aegis_violations_committed"] += int(ep["committed_violations"])
                audit_sub["aegis_double_fills"] += int(ep["double_fills"])
                audit_sub["aegis_inventory_cap_breaches"] += int(ep["inventory_cap_breaches"])
                audit_sub["aegis_blocked_pre_commit"] += int(ep["blocked_by_invariants"])
                for rcode, cnt in ep["rejection_by_reason"].items():
                    audit_sub["rejection_reasons"][rcode] = (
                        audit_sub["rejection_reasons"].get(rcode, 0) + int(cnt)
                    )

        guard_counts: Dict[str, int] = {}
        for ep in eps:
            for rcode, cnt in ep["rejection_by_reason"].items():
                guard_counts[rcode] = guard_counts.get(rcode, 0) + int(cnt)
        if collect_audit and strat_name == "NaiveWithGuards":
            audit_sub["naive_guards_reasons"] = guard_counts

        pnls = [float(ep["pnl"]) for ep in eps]
        pnl_mean, ci_lo, ci_hi = bootstrap_mean_ci(pnls, resamples=1000, seed=20261205)
        pnl_std = float(np.std(np.asarray(pnls, dtype=float), ddof=1)) if len(pnls) > 1 else 0.0
        unann_ir = (pnl_mean / pnl_std) if pnl_std > 1e-12 else 0.0

        sorted_pnls = sorted(pnls)
        worst_pnl = float(sorted_pnls[0]) if sorted_pnls else 0.0
        p5_pnl = float(np.percentile(np.asarray(pnls, dtype=float), 5)) if sorted_pnls else 0.0
        tail_k = max(1, int(round(0.05 * len(sorted_pnls)))) if sorted_pnls else 0
        cvar_5 = float(np.mean(sorted_pnls[:tail_k])) if tail_k > 0 else 0.0

        paired_diffs = [pnls[i] - naive_pnls[i] for i in range(len(pnls))]
        diff_mean, diff_lo, diff_hi = bootstrap_mean_ci(paired_diffs, resamples=1000, seed=20261206)

        ks_triggers = sum(1 for ep in eps if ep["kill_switch_triggered"])
        overshoots = [float(ep["overshoot_dollars"]) for ep in eps]
        dds = [float(ep["max_drawdown"]) for ep in eps]

        regime_summary[strat_name] = {
            "n_seeds": len(eps),
            "pnl_mean": round(pnl_mean, 4),
            "pnl_std": round(pnl_std, 4),
            "unannualized_mean_over_std": round(unann_ir, 4),
            "worst_seed_pnl": round(worst_pnl, 4),
            "p5_pnl": round(p5_pnl, 4),
            "cvar_5": round(cvar_5, 4),
            "pnl_ci95_low": round(ci_lo, 4),
            "pnl_ci95_high": round(ci_hi, 4),
            "paired_diff_vs_naive_mean": round(diff_mean, 4),
            "paired_diff_vs_naive_ci95_low": round(diff_lo, 4),
            "paired_diff_vs_naive_ci95_high": round(diff_hi, 4),
            "sharpe_mean": round(float(np.mean([ep["sharpe"] for ep in eps])), 4),
            "max_drawdown_mean": round(float(np.mean(dds)), 4),
            "worst_seed_max_drawdown": round(max(dds) if dds else 0.0, 4),
            "max_drawdown_pct_mean": round(float(np.mean([ep["max_drawdown_pct"] for ep in eps])), 4),
            "kill_switch_triggers": ks_triggers,
            "max_overshoot_dollars": round(max(overshoots) if overshoots else 0.0, 4),
            "mean_overshoot_dollars": round(float(np.mean(overshoots)) if overshoots else 0.0, 4),
            "peak_abs_inventory_mean": round(float(np.mean([ep["peak_abs_inventory"] for ep in eps])), 2),
            "fill_count_mean": round(float(np.mean([ep["fill_count"] for ep in eps])), 2),
            "quote_uptime_pct_mean": round(float(np.mean([ep["quote_uptime_pct"] for ep in eps])), 2),
            "avg_quoted_spread_bps_mean": round(
                float(np.mean([ep["avg_quoted_spread_bps"] for ep in eps])), 2
            ),
            "toxic_fill_rate_mean": round(float(np.mean([ep["toxic_fill_rate"] for ep in eps])), 4),
            "markout_1_bps_mean": round(float(np.mean([ep["markout_1_bps"] for ep in eps])), 4),
            "markout_5_bps_mean": round(float(np.mean([ep["markout_5_bps"] for ep in eps])), 4),
            "markout_20_bps_mean": round(float(np.mean([ep["markout_20_bps"] for ep in eps])), 4),
            "adverse_selection_loss_mean": round(
                float(np.mean([ep["adverse_selection_loss"] for ep in eps])), 4
            ),
            "guard_counts": guard_counts,
        }

    return regime_summary, audit_sub


def export_parity_traces(
    seeds: Sequence[int] = (1001, 1002, 1003, 1004, 1005),
    regimes: Sequence[str] = ("jump_flash_crash", "latency_attack"),
    num_ticks: int = 80,
) -> Dict[str, Any]:
    """Generates sequential AegisMM order traces evaluated via Python port for E2E TS Gateway comparison."""
    cfg = load_quant_config()
    port_policy = _cfg_to_port_policy(cfg, toxic_min_samples=1_000_000)
    episodes: List[Dict[str, Any]] = []
    for regime in regimes:
        for seed in seeds:
            path = generate_market_path(regime, seed, cfg, num_ticks)
            events: List[Dict[str, Any]] = []
            strat = AegisMMStrategy(
                gamma=cfg.gamma,
                kappa=cfg.kappa,
                horizon_years=cfg.horizon_years,
                inv_throttle_ratio=cfg.inv_throttle_ratio,
                inv_soft_skew_ratio=cfg.inv_soft_skew_ratio,
                jump_vol_ratio_trigger=cfg.jump_vol_ratio_trigger,
                jump_return_zscore_trigger=cfg.jump_return_zscore_trigger,
                jump_pause_ticks=cfg.jump_pause_ticks,
                jump_cooldown_ticks=cfg.jump_cooldown_ticks,
                jump_widen_mult=cfg.jump_widen_mult,
                enable_jump_detector=True,
                include_bond_analytics=False,
            )
            simulate_episode(
                strategy_name="AegisMM",
                strategy=strat,
                path=path,
                cfg=cfg,
                enforce_invariants=True,
                enforce_kill_switch=True,
                adaptive_toxicity=False,
                port_policy=port_policy,
                record_parity_events=events,
            )
            episodes.append({"regime": regime, "seed": seed, "events": events})
    return {"config_hash": cfg.config_hash, "episodes": episodes}


def _chunk_seeds(seeds: Sequence[int], chunk_size: int = 25) -> List[List[int]]:
    return [list(seeds[i : i + chunk_size]) for i in range(0, len(seeds), chunk_size)]


def run_strategy_benchmark(*, quick: bool = False, include_long: bool = False) -> Dict[str, Any]:
    t0 = time.perf_counter()
    cfg = load_quant_config()
    fresh_seeds = EVAL_SEEDS_QUICK if quick else EVAL_SEEDS_FRESH
    seen_dev_seeds = SEEN_DEV_SEEDS_1001[:10] if quick else SEEN_DEV_SEEDS_1001

    tasks: List[Tuple[str, str, List[int], int]] = []
    for r in REGIMES:
        for ch in _chunk_seeds(fresh_seeds, 25):
            tasks.append(("eval_fresh", r, ch, TICKS_PER_EPISODE))
        for ch in _chunk_seeds(seen_dev_seeds, 25):
            tasks.append(("seen_dev_1001", r, ch, TICKS_PER_EPISODE))
        tasks.append(("dev_1_20", r, list(DEV_SEEDS), TICKS_PER_EPISODE))
    if include_long:
        for r in LONG_HORIZON_REGIMES:
            for ch in _chunk_seeds(LONG_HORIZON_SEEDS, 5):
                tasks.append(("long_horizon", r, ch, LONG_HORIZON_TICKS))

    workers = min(len(tasks), max(1, os.cpu_count() or 1))
    grouped: Dict[Tuple[str, str], Dict[str, List[Dict[str, Any]]]] = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for tag, regime, _status, eps in pool.map(_run_regime_chunk_worker, tasks):
            bucket = grouped.setdefault((tag, regime), {s: [] for s in STRATEGY_ORDER})
            for sname, ep in eps:
                bucket[sname].append(ep)

    per_regime: Dict[str, Dict[str, Any]] = {}
    seen_dev_regimes: Dict[str, Dict[str, Any]] = {}
    dev_regimes: Dict[str, Dict[str, Any]] = {}
    long_regimes: Dict[str, Dict[str, Any]] = {}

    invariant_totals: Dict[str, Any] = {
        "aegis_violations_committed": 0,
        "aegis_double_fills": 0,
        "aegis_inventory_cap_breaches": 0,
        "aegis_blocked_pre_commit": 0,
        "rejection_reasons": {},
    }
    naive_guard_totals_by_regime: Dict[str, Dict[str, int]] = {}

    for r in REGIMES:
        reg_summary, audit_sub = _aggregate_regime_episodes(
            grouped[("eval_fresh", r)], collect_audit=True
        )
        per_regime[r] = reg_summary
        invariant_totals["aegis_violations_committed"] += audit_sub["aegis_violations_committed"]
        invariant_totals["aegis_double_fills"] += audit_sub["aegis_double_fills"]
        invariant_totals["aegis_inventory_cap_breaches"] += audit_sub["aegis_inventory_cap_breaches"]
        invariant_totals["aegis_blocked_pre_commit"] += audit_sub["aegis_blocked_pre_commit"]
        for rcode, cnt in audit_sub["rejection_reasons"].items():
            invariant_totals["rejection_reasons"][rcode] = (
                invariant_totals["rejection_reasons"].get(rcode, 0) + cnt
            )
        naive_guard_totals_by_regime[r] = audit_sub["naive_guards_reasons"]

        seen_sum, _ = _aggregate_regime_episodes(grouped[("seen_dev_1001", r)], collect_audit=False)
        seen_dev_regimes[r] = seen_sum

        dev_sum, _ = _aggregate_regime_episodes(grouped[("dev_1_20", r)], collect_audit=False)
        dev_regimes[r] = dev_sum

    if include_long:
        for r in LONG_HORIZON_REGIMES:
            l_sum, _ = _aggregate_regime_episodes(grouped[("long_horizon", r)], collect_audit=False)
            long_regimes[r] = l_sum

    if (
        invariant_totals["aegis_violations_committed"] != 0
        or invariant_totals["aegis_double_fills"] != 0
        or invariant_totals["aegis_inventory_cap_breaches"] != 0
    ):
        raise RuntimeError(f"Strategy benchmark invariant violation detected: {invariant_totals}")

    return {
        "mode": "quick" if quick else "full",
        "include_long": include_long,
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "dev_seeds": f"{DEV_SEEDS[0]}..{DEV_SEEDS[-1]} ({len(DEV_SEEDS)} seeds) & {VAL_SEEDS[0]}..{VAL_SEEDS[-1]} (20 val seeds)",
        "seen_dev_seeds_1001": f"{seen_dev_seeds[0]}..{seen_dev_seeds[-1]} ({len(seen_dev_seeds)} previously seen seeds)",
        "eval_seeds": f"{fresh_seeds[0]}..{fresh_seeds[-1]} ({len(fresh_seeds)} fresh unseen held-out seeds)",
        "long_seeds": f"{LONG_HORIZON_SEEDS[0]}..{LONG_HORIZON_SEEDS[-1]} ({len(LONG_HORIZON_SEEDS)} seeds, {LONG_HORIZON_TICKS} ticks)",
        "ticks_per_episode": TICKS_PER_EPISODE,
        "dt_sec": DT_SEC,
        "invariant_evaluator": (
            "Python 1-to-1 port (app/invariant_port.py: evaluate_fill_python_port), parity-verified "
            "against 25 TypeScript InvariantValidator golden boundary vectors and 5-seed x 2-regime E2E AegisGateway traces."
        ),
        "sharpe_formula": (
            "Per-seed Sharpe = (mean(r_t) / std(r_t, ddof=1)) * sqrt(1 / effective_dt_years), "
            "where r_t = (pnl_t - pnl_{t-1}) / initial_capital and effective_dt_years = "
            "(dt_sec * 60) / (252 * 6.5 * 3600) => annualization = sqrt(982800) = 991.3627; 0.0 if std(r_t) == 0."
        ),
        "cvar_formula": "CVaR(5%) = mean of worst k=max(1, round(0.05 * n_seeds)) seed PnLs.",
        "bootstrap_resamples": 1000,
        "config_hash": cfg.config_hash,
        "frozen_params": {
            "initial_capital": cfg.initial_capital,
            "default_max_inventory": cfg.default_max_inventory,
            "max_inventory_by_symbol": cfg.max_inventory_by_symbol,
            "max_notional_exposure": cfg.max_notional_exposure,
            "max_drawdown_pct": cfg.max_drawdown_pct,
            "max_quote_age_ms": cfg.max_quote_age_ms,
            "max_clock_skew_ms": cfg.max_clock_skew_ms,
            "fat_finger_mode": cfg.fat_finger_mode,
            "max_price_band_pct": cfg.max_price_band_pct,
            "max_yield_band_bps": cfg.max_yield_band_bps,
            "warn_toxic_fill_rate": cfg.warn_toxic_fill_rate,
            "max_toxic_fill_rate": cfg.max_toxic_fill_rate,
            "gamma": cfg.gamma,
            "kappa": cfg.kappa,
            "horizon_years": cfg.horizon_years,
            "mean_reversion_kappa": cfg.mean_reversion_kappa,
            "jump_vol_ratio_trigger": cfg.jump_vol_ratio_trigger,
            "jump_return_zscore_trigger": cfg.jump_return_zscore_trigger,
            "jump_pause_ticks": cfg.jump_pause_ticks,
            "jump_cooldown_ticks": cfg.jump_cooldown_ticks,
            "jump_widen_mult": cfg.jump_widen_mult,
        },
        "invariants": invariant_totals,
        "naive_guard_totals_by_regime": naive_guard_totals_by_regime,
        "regimes": per_regime,
        "seen_dev_regimes_1001": seen_dev_regimes,
        "dev_regimes": dev_regimes,
        "long_horizon_regimes": long_regimes,
    }


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description="AegisMM deterministic paired strategy benchmark")
    parser.add_argument("--quick", action="store_true", help="Run reduced seed count (10 fresh held-out seeds) for CI")
    parser.add_argument("--long", action="store_true", help="Include 2000-tick long-horizon benchmark on seeds 2001..2020")
    parser.add_argument("--out", type=str, default="", help="Optional JSON output path")
    args = parser.parse_args()

    payload = run_strategy_benchmark(quick=bool(args.quick), include_long=bool(args.long))
    rendered = json.dumps(payload, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    else:
        print(rendered)
