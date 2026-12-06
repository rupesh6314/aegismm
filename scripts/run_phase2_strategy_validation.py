from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[1]
QUANT_DIR = ROOT_DIR / "src" / "quant-engine"
if str(QUANT_DIR) not in sys.path:
    sys.path.insert(0, str(QUANT_DIR))

from app.bond_analytics import compute_bond_risk_metrics
from app.config import QuantConfig, load_quant_config
from app.invariant_port import PortFillInput, PortPolicyConfig, PortPositionState, evaluate_fill_python_port
from app.market_sim import MarketSimulator
from app.models import CounterpartyType, Side
from app.strategy import (
    ASNoDefenseStrategy,
    ASSimpleCircuitBreakerStrategy,
    AegisMMStrategy,
    MarketMakingStrategy,
    MarketSnapshot,
    NaiveFixedSpreadStrategy,
    NaiveWithGuardsStrategy,
    StrategyFill,
)
from app.strategy_bench import (
    DT_SEC,
    SHARPE_ANNUALIZATION,
    SIM_EFFECTIVE_DT_YEARS,
    SimPosition,
    TICKS_PER_EPISODE,
    TOXIC_MARKOUT_THRESHOLD_BPS,
    _apply_position_fill,
    _build_strategy_factories,
    _cfg_to_port_policy,
)
from app.toxicity import ToxicityTracker

SEEDS: List[int] = list(range(1, 21))

REGIMES_12: Tuple[Tuple[str, Dict[str, Any]], ...] = (
    ("calm", {"vol_mult": 1.0, "latency_ms": 0, "packet_loss_prob": 0.0, "pred_aggr": 0.25, "freeze_after": None, "shocks": {}}),
    ("normal_mean_reverting", {"vol_mult": 1.2, "latency_ms": 20, "packet_loss_prob": 0.0, "pred_aggr": 0.8, "freeze_after": None, "shocks": {}}),
    ("high_volatility", {"vol_mult": 2.8, "latency_ms": 40, "packet_loss_prob": 0.0, "pred_aggr": 1.0, "freeze_after": None, "shocks": {}}),
    ("sudden_price_jumps", {"vol_mult": 1.5, "latency_ms": 40, "packet_loss_prob": 0.0, "pred_aggr": 1.2, "freeze_after": None, "shocks": {30: 300.0, 60: -300.0}}),
    ("flash_crash", {"vol_mult": 2.0, "latency_ms": 60, "packet_loss_prob": 0.0, "pred_aggr": 1.6, "freeze_after": None, "shocks": {35: -350.0, 65: -250.0}}),
    ("extreme_crash", {"vol_mult": 3.5, "latency_ms": 120, "packet_loss_prob": 0.0, "pred_aggr": 2.8, "freeze_after": None, "shocks": {25: -1200.0, 45: -1200.0, 65: -1000.0}}),
    ("predator_flow", {"vol_mult": 1.3, "latency_ms": 140, "packet_loss_prob": 0.0, "pred_aggr": 2.6, "freeze_after": None, "shocks": {}}),
    ("noise_flow_only", {"vol_mult": 1.0, "latency_ms": 0, "packet_loss_prob": 0.0, "pred_aggr": 0.0, "freeze_after": None, "shocks": {}}),
    ("high_latency", {"vol_mult": 1.2, "latency_ms": 600, "packet_loss_prob": 0.0, "pred_aggr": 1.5, "freeze_after": None, "shocks": {}}),
    ("packet_loss", {"vol_mult": 1.4, "latency_ms": 40, "packet_loss_prob": 0.25, "pred_aggr": 1.4, "freeze_after": None, "shocks": {}}),
    ("combined_vol_predator", {"vol_mult": 2.6, "latency_ms": 80, "packet_loss_prob": 0.0, "pred_aggr": 2.8, "freeze_after": None, "shocks": {}}),
    ("combined_latency_adverse", {"vol_mult": 1.8, "latency_ms": 350, "packet_loss_prob": 0.05, "pred_aggr": 3.0, "freeze_after": None, "shocks": {}}),
)


@dataclass(frozen=True)
class TickSymObs:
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
class TickStep:
    seq: int
    now_ms: int
    freeze_quotes: bool
    predator_aggression: float
    by_symbol: Dict[str, TickSymObs]


@dataclass(frozen=True)
class FillEvent:
    tick_idx: int
    symbol: str
    side: Side
    fill_price: float
    true_fv_at_fill: float
    quantity: int
    counterparty: CounterpartyType


def generate_regime_path(
    regime_idx: int,
    params: Dict[str, Any],
    seed: int,
    cfg: QuantConfig,
    num_ticks: int = TICKS_PER_EPISODE,
) -> List[TickStep]:
    vol_mult = float(params["vol_mult"])
    latency_ms = int(params["latency_ms"])
    pkt_loss = float(params["packet_loss_prob"])
    aggression = float(params["pred_aggr"])
    freeze_after: Optional[int] = params["freeze_after"]
    shocks: Dict[int, float] = dict(params["shocks"])

    market = MarketSimulator(
        specs=list(cfg.instruments.values()),
        seed=seed,
        max_inventory_by_symbol=cfg.max_inventory_by_symbol,
        default_max_inventory=cfg.default_max_inventory,
        mean_reversion_kappa=cfg.mean_reversion_kappa,
    )
    rng = np.random.default_rng(seed * 1009 + (regime_idx + 1) * 97)
    history: Dict[str, Deque[Tuple[int, float]]] = {
        sym: deque(maxlen=max(4, latency_ms // 100 + 4)) for sym in market.specs
    }
    last_received: Dict[str, Tuple[int, float]] = {}
    base_wall_ms = 1_700_000_000_000
    steps: List[TickStep] = []

    for t in range(num_ticks):
        now_ms = base_wall_ms + t * 100
        if t in shocks:
            for st in market.states.values():
                st.inject_shock(shocks[t])

        stepped = market.step_all(dt_sec=DT_SEC, vol_multiplier=vol_mult)
        freeze_now = freeze_after is not None and t >= freeze_after
        by_sym: Dict[str, TickSymObs] = {}

        for sym, (true_fv, vol_annual) in stepped.items():
            st = market.states[sym]
            history[sym].append((now_ms, true_fv))

            target_ts = now_ms - latency_ms
            best_ts, best_fv = history[sym][0]
            for h_ts, h_fv in history[sym]:
                if h_ts <= target_ts:
                    best_ts, best_fv = h_ts, h_fv

            # Deterministic packet drop retains previous received observation (stale age increases)
            if sym not in last_received or float(rng.random()) >= pkt_loss:
                last_received[sym] = (best_ts, best_fv)
            perceived_ts, perceived_fv = last_received[sym]

            mid_px, imbalance = st.sample_l2_summary()
            by_sym[sym] = TickSymObs(
                true_fv=true_fv,
                vol_annual=vol_annual,
                mid_price=mid_px,
                imbalance=imbalance,
                perceived_fv=perceived_fv,
                perceived_source_ts_ms=perceived_ts,
                momentum_bps=st.momentum_bps(),
                u_pred=float(rng.random()),
                u_noise=float(rng.random()),
                u_noise_side=float(rng.random()),
            )

        steps.append(
            TickStep(
                seq=t + 1,
                now_ms=now_ms,
                freeze_quotes=freeze_now,
                predator_aggression=aggression,
                by_symbol=by_sym,
            )
        )
    return steps


def run_validation_episode(
    *,
    strategy_name: str,
    strategy: MarketMakingStrategy,
    path: List[TickStep],
    cfg: QuantConfig,
    guard_mode: str,
    enforce_kill_switch: bool,
    adaptive_toxicity: bool,
    shocks_dict: Dict[int, float],
) -> Dict[str, Any]:
    positions: Dict[str, SimPosition] = {
        sym: SimPosition(inventory=0, avg_cost=spec.ref_price, realized_pnl=0.0)
        for sym, spec in cfg.instruments.items()
    }
    policy = _cfg_to_port_policy(cfg)
    unit_dv01_by_sym = {
        sym: compute_bond_risk_metrics(spec, spec.ref_price, 0).unit_dv01
        for sym, spec in cfg.instruments.items()
    }
    toxicity_tracker = ToxicityTracker(
        toxic_threshold_bps=TOXIC_MARKOUT_THRESHOLD_BPS,
        instruments=cfg.instruments,
    )

    halted = False
    adaptive_spread_mult = 1.0
    fills: List[FillEvent] = []
    pnl_series: List[float] = []
    peak_equity_pnl = 0.0
    max_drawdown_dollars = 0.0
    gross_notional_samples: List[float] = []
    abs_inv_ratio_samples: List[float] = []
    abs_dv01_samples: List[float] = []

    total_quote_slots = 0
    active_two_sided_quotes = 0
    buy_fills = 0
    sell_fills = 0
    turnover = 0.0
    gross_spread_capture = 0.0

    # Recovery tracking after shock ticks
    shock_ticks = sorted(shocks_dict.keys())
    shock_peak_pre: Optional[float] = None
    in_shock_drawdown = False
    shock_start_tick = 0
    recovery_durations: List[int] = []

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
                adaptive_spread_mult = 2.6
            elif rolling_toxic >= cfg.warn_toxic_fill_rate:
                adaptive_spread_mult = 1.65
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
                adaptive_spread_mult=adaptive_spread_mult,
                halted=halted if (enforce_kill_switch or guard_mode != "none") else False,
                freeze_quotes=step.freeze_quotes if guard_mode == "aegis_full" else False,
            )
            strategy.on_market_data(snap)
            quote = strategy.quote()
            if quote is None or quote.status == "HALTED":
                continue

            if quote.bid_size > 0 and quote.ask_size > 0:
                active_two_sided_quotes += 1

            cand_side: Optional[Side] = None
            cand_price = 0.0
            cand_qty = 0
            cand_cp = CounterpartyType.NOISE_FLOW

            bid_edge_bps = ((quote.bid_price - obs.true_fv) / max(1e-6, obs.true_fv)) * 10000.0
            ask_edge_bps = ((obs.true_fv - quote.ask_price) / max(1e-6, obs.true_fv)) * 10000.0
            best_edge_bps = max(bid_edge_bps, ask_edge_bps)
            if step.predator_aggression > 0.0 and best_edge_bps > 0.4:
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

            mm_side = Side.BUY if cand_side == Side.SELL else Side.SELL

            if guard_mode == "aegis_full":
                port_positions: Dict[str, PortPositionState] = {}
                port_total_pnl = 0.0
                for psym, pstate in positions.items():
                    lm = step.by_symbol[psym].mid_price
                    mtm = round((lm - pstate.avg_cost) * pstate.inventory, 6) if pstate.inventory != 0 else 0.0
                    port_positions[psym] = PortPositionState(
                        symbol=psym,
                        inventory=pstate.inventory,
                        avg_cost=pstate.avg_cost,
                        realized_pnl=pstate.realized_pnl,
                        mtm_pnl=mtm,
                        last_mid=lm,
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
                if not eval_res.allowed:
                    if eval_res.trigger_kill_switch and enforce_kill_switch:
                        halted = True
                    continue
            elif guard_mode == "gateway_matched":
                signed_delta = cand_qty if mm_side == Side.BUY else -cand_qty
                cur_pos = positions[sym]
                projected_inv = cur_pos.inventory + signed_delta
                is_risk_reducing = abs(projected_inv) < abs(cur_pos.inventory)
                cap = cfg.max_inventory_by_symbol.get(sym, cfg.default_max_inventory)
                if halted or quote.quote_age_ms > cfg.max_quote_age_ms or (abs(projected_inv) > cap and not is_risk_reducing):
                    continue
                proj_notional = 0.0
                mtm_tot = 0.0
                real_tot = 0.0
                for psym, pstate in positions.items():
                    pm = step.by_symbol[psym].mid_price
                    inv_i = projected_inv if psym == sym else pstate.inventory
                    px_i = cand_price if psym == sym else pm
                    proj_notional += abs(inv_i * px_i)
                    real_tot += pstate.realized_pnl
                    mtm_tot += (pm - pstate.avg_cost) * pstate.inventory if pstate.inventory != 0 else 0.0
                if proj_notional > cfg.max_notional_exposure and not is_risk_reducing:
                    continue
                pk_cap = max(cfg.initial_capital, cfg.initial_capital + max(peak_equity_pnl, real_tot + mtm_tot))
                if ((pk_cap - (cfg.initial_capital + real_tot + mtm_tot)) / pk_cap) > cfg.max_drawdown_pct:
                    halted = True
                    continue
            elif guard_mode == "kill_only" and halted:
                continue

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
                FillEvent(
                    tick_idx=t_idx,
                    symbol=sym,
                    side=mm_side,
                    fill_price=cand_price,
                    true_fv_at_fill=obs.true_fv,
                    quantity=cand_qty,
                    counterparty=cand_cp,
                )
            )
            if mm_side == Side.BUY:
                buy_fills += 1
                gross_spread_capture += (obs.true_fv - cand_price) * cand_qty
            else:
                sell_fills += 1
                gross_spread_capture += (cand_price - obs.true_fv) * cand_qty
            turnover += cand_price * cand_qty
            toxicity_tracker.register_fill(
                trade_id=f"{strategy_name}:{t_idx}:{sym}",
                seq=step.seq,
                symbol=sym,
                side=mm_side,
                fill_price=cand_price,
                quantity=cand_qty,
                fill_ts_ms=step.now_ms,
                baseline_mids=step_mids,
            )

        realized_tot = sum(p.realized_pnl for p in positions.values())
        mtm_tot = sum(
            (step.by_symbol[psym].mid_price - pstate.avg_cost) * pstate.inventory
            if pstate.inventory != 0
            else 0.0
            for psym, pstate in positions.items()
        )
        total_pnl = realized_tot + mtm_tot
        pnl_series.append(total_pnl)

        gross_notional_now = sum(abs(p.inventory * step.by_symbol[psym].mid_price) for psym, p in positions.items())
        gross_notional_samples.append(gross_notional_now)
        net_dv01_now = sum(p.inventory * unit_dv01_by_sym[psym] for psym, p in positions.items())
        abs_dv01_samples.append(abs(net_dv01_now))
        inv_ratios = [
            abs(p.inventory) / max(1, cfg.max_inventory_by_symbol.get(psym, cfg.default_max_inventory))
            for psym, p in positions.items()
        ]
        abs_inv_ratio_samples.append(sum(inv_ratios) / len(inv_ratios))

        if t_idx in shock_ticks:
            shock_peak_pre = peak_equity_pnl
            in_shock_drawdown = True
            shock_start_tick = t_idx
        elif in_shock_drawdown and shock_peak_pre is not None and total_pnl >= shock_peak_pre:
            recovery_durations.append(t_idx - shock_start_tick)
            in_shock_drawdown = False

        if total_pnl > peak_equity_pnl:
            peak_equity_pnl = total_pnl
        peak_capital = max(cfg.initial_capital, cfg.initial_capital + peak_equity_pnl)
        curr_capital = cfg.initial_capital + total_pnl
        dd = max(0.0, peak_capital - curr_capital)
        max_drawdown_dollars = max(max_drawdown_dollars, dd)
        dd_pct = dd / max(1e-6, peak_capital)
        if enforce_kill_switch and dd_pct > cfg.max_drawdown_pct:
            halted = True

    if in_shock_drawdown:
        recovery_durations.append(-1)  # did not recover before episode end

    final_realized = sum(p.realized_pnl for p in positions.values())
    last_step = path[-1]
    final_mtm = sum(
        (last_step.by_symbol[psym].mid_price - pstate.avg_cost) * pstate.inventory
        if pstate.inventory != 0
        else 0.0
        for psym, pstate in positions.items()
    )
    final_total = final_realized + final_mtm

    if len(pnl_series) >= 2:
        rets = [(pnl_series[i] - pnl_series[i - 1]) / cfg.initial_capital for i in range(1, len(pnl_series))]
        mean_r = sum(rets) / len(rets)
        var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        std_r = math.sqrt(var_r)
        sharpe_scaled = (mean_r / std_r) * SHARPE_ANNUALIZATION if std_r > 1e-12 else 0.0
        sharpe_raw_tick = (mean_r / std_r) if std_r > 1e-12 else 0.0
    else:
        sharpe_scaled = 0.0
        sharpe_raw_tick = 0.0

    m100_vals: List[float] = []
    m500_vals: List[float] = []
    m1000_vals: List[float] = []
    toxic_500 = 0
    n_ticks = len(path)
    for f in fills:
        for horizon, target in ((1, m100_vals), (5, m500_vals), (10, m1000_vals)):
            if f.tick_idx + horizon < n_ticks:
                fut_mid = path[f.tick_idx + horizon].by_symbol[f.symbol].mid_price
                signed_move = (fut_mid - f.fill_price) if f.side == Side.BUY else (f.fill_price - fut_mid)
                bps = (signed_move / max(1e-6, f.fill_price)) * 10000.0
                target.append(bps)
                if horizon == 5 and bps < -TOXIC_MARKOUT_THRESHOLD_BPS:
                    toxic_500 += 1

    fee_05 = turnover * 0.00005
    fee_10 = turnover * 0.00010
    fee_20 = turnover * 0.00020

    return {
        "realized_pnl": final_realized,
        "unrealized_pnl": final_mtm,
        "total_pnl": final_total,
        "net_pnl_fee_05bps": final_total - fee_05,
        "net_pnl_fee_10bps": final_total - fee_10,
        "net_pnl_fee_20bps": final_total - fee_20,
        "spread_capture": gross_spread_capture,
        "drift_inventory_pnl": final_total - gross_spread_capture,
        "max_drawdown": max_drawdown_dollars,
        "sharpe_scaled": sharpe_scaled,
        "sharpe_raw_tick": sharpe_raw_tick,
        "fill_count": len(fills),
        "buy_fills": buy_fills,
        "sell_fills": sell_fills,
        "quote_uptime_pct": 100.0 * active_two_sided_quotes / max(1, total_quote_slots),
        "fill_rate_pct": 100.0 * len(fills) / max(1, total_quote_slots),
        "quote_to_fill_ratio": (total_quote_slots / len(fills)) if fills else float(total_quote_slots),
        "toxic_fill_rate": (toxic_500 / len(m500_vals)) if m500_vals else 0.0,
        "markout_100_bps": (sum(m100_vals) / len(m100_vals)) if m100_vals else 0.0,
        "markout_500_bps": (sum(m500_vals) / len(m500_vals)) if m500_vals else 0.0,
        "markout_1000_bps": (sum(m1000_vals) / len(m1000_vals)) if m1000_vals else 0.0,
        "mean_inv_util_pct": 100.0 * (sum(abs_inv_ratio_samples) / len(abs_inv_ratio_samples)),
        "peak_inv_util_pct": 100.0 * max(abs_inv_ratio_samples),
        "mean_abs_dv01": sum(abs_dv01_samples) / len(abs_dv01_samples),
        "peak_abs_dv01": max(abs_dv01_samples),
        "peak_cap_util_pct": 100.0 * max(gross_notional_samples) / cfg.initial_capital,
        "turnover": turnover,
        "turnover_x": turnover / cfg.initial_capital,
        "halted_pct": 100.0 if halted else 0.0,
        "recovery_ticks": recovery_durations,
    }


def main() -> None:
    t0 = time.perf_counter()
    cfg = load_quant_config()
    factories = _build_strategy_factories(cfg)

    summary: Dict[str, Any] = {
        "configHash": cfg.config_hash,
        "seeds": SEEDS,
        "ticksPerEpisode": TICKS_PER_EPISODE,
        "dtSec": DT_SEC,
        "sharpeAnnualizationFactor": SHARPE_ANNUALIZATION,
        "simEffectiveDtYears": SIM_EFFECTIVE_DT_YEARS,
        "regimes": {},
    }

    for r_idx, (r_name, r_params) in enumerate(REGIMES_12):
        by_strat: Dict[str, List[Dict[str, Any]]] = {s[0]: [] for s in factories}
        for seed in SEEDS:
            path = generate_regime_path(r_idx, r_params, seed, cfg)
            for s_name, s_factory, _enf_inv, enforce_ks, adapt_tox, g_mode in factories:
                ep = run_validation_episode(
                    strategy_name=s_name,
                    strategy=s_factory(),
                    path=path,
                    cfg=cfg,
                    guard_mode=g_mode,
                    enforce_kill_switch=enforce_ks,
                    adaptive_toxicity=adapt_tox,
                    shocks_dict=r_params["shocks"],
                )
                by_strat[s_name].append(ep)

        regime_agg: Dict[str, Any] = {}
        for s_name, eps in by_strat.items():
            rec_all = [d for e in eps for d in e["recovery_ticks"]]
            rec_valid = [d for d in rec_all if d >= 0]
            rec_failed = sum(1 for d in rec_all if d < 0)
            keys = [k for k in eps[0].keys() if k != "recovery_ticks"]
            agg = {k: round(float(np.mean([e[k] for e in eps])), 4) for k in keys}
            agg["worst_drawdown"] = round(float(max(e["max_drawdown"] for e in eps)), 4)
            agg["mean_recovery_ticks"] = round(float(np.mean(rec_valid)), 2) if rec_valid else None
            agg["unrecovered_shock_episodes"] = rec_failed
            regime_agg[s_name] = agg

        summary["regimes"][r_name] = regime_agg
        aeg = regime_agg["AegisMM"]
        print(
            f"[2D] {r_name:24s} AegisMM tot={aeg['total_pnl']:+7.2f} real={aeg['realized_pnl']:+7.2f} "
            f"sprdCap={aeg['spread_capture']:+7.2f} drift={aeg['drift_inventory_pnl']:+7.2f} "
            f"dd={aeg['max_drawdown']:6.2f} tox={aeg['toxic_fill_rate']*100:4.1f}% "
            f"m500={aeg['markout_500_bps']:+5.2f}bps fills={aeg['fill_count']:.1f}",
            file=sys.stderr,
        )

    out_path = ROOT_DIR / "bench" / "phase2_baseline_strategy.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Wrote {out_path} in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    main()
