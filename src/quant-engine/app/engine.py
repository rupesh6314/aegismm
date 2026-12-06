from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List, Optional, Set
from fastapi import WebSocket

from .bond_analytics import compute_portfolio_dv01
from .chaos import ChaosPipeline
from .config import QuantConfig, load_quant_config
from .market_sim import MarketSimulator
from .models import (
    ChaosConfig,
    FillProposal,
    MarketShockRequest,
    OrderBookSnapshot,
    PolicyFeedback,
    QuoteEvent,
    Side,
    TickEnvelope,
    utc_now_ms,
)
from .phase3_strategy import Phase3AdaptiveStrategy
from .predator import AdversarialPredator
from .quoter import AvellanedaStoikovQuoter
from .strategy import JumpVolatilityDetector, MarketSnapshot, StrategyFill
from .transport import RedisStreamBridge


class QuantSimulationEngine:
    """
    Coordinates:
    1. Multi-asset fixed-income L2 order book & jump-diffusion simulator
    2. Newton-Raphson YTM & portfolio DV01 bond analytics
    3. Chaos injection pipeline (feed lag, packet loss, quote freeze)
    4. Exact Avellaneda-Stoikov market maker
    5. Adversarial Predator agent + noise order flow
    6. WebSocket + Redis Streams transport & Gateway policy rollback
    """

    def __init__(
        self,
        tick_interval_sec: Optional[float] = None,
        seed: int = 42,
        redis_url: Optional[str] = None,
        config: Optional[QuantConfig] = None,
        strategy_profile: Optional[str] = None,
    ) -> None:
        self.config = config or load_quant_config()
        self._seed = seed
        raw_profile = (
            strategy_profile
            if strategy_profile is not None
            else (os.getenv("AEGIS_STRATEGY_PROFILE") or "phase2_baseline")
        ).strip().lower()
        self.strategy_profile: str = (
            "phase3_adaptive" if raw_profile in ("phase3_adaptive", "phase3") else "phase2_baseline"
        )
        self.tick_interval_sec = (
            tick_interval_sec if tick_interval_sec is not None else self.config.tick_interval_sec
        )
        self.market = MarketSimulator(
            specs=list(self.config.instruments.values()),
            seed=seed,
            max_inventory_by_symbol=self.config.max_inventory_by_symbol,
            default_max_inventory=self.config.default_max_inventory,
            mean_reversion_kappa=self.config.mean_reversion_kappa,
        )
        self.chaos = ChaosPipeline(seed=seed + 1, buffer_maxlen=self.config.chaos_buffer_maxlen)
        self.quoter = AvellanedaStoikovQuoter(
            gamma=self.config.gamma,
            kappa=self.config.kappa,
            horizon_years=self.config.horizon_years,
            inv_throttle_ratio=self.config.inv_throttle_ratio,
            inv_soft_skew_ratio=self.config.inv_soft_skew_ratio,
        )
        self.predator = AdversarialPredator(seed=seed + 2)
        self.jump_detector = JumpVolatilityDetector(
            vol_ratio_trigger=self.config.jump_vol_ratio_trigger,
            return_zscore_trigger=self.config.jump_return_zscore_trigger,
            pause_ticks=self.config.jump_pause_ticks,
            cooldown_ticks=self.config.jump_cooldown_ticks,
            widen_mult=self.config.jump_widen_mult,
        )
        self.phase3_strategy = Phase3AdaptiveStrategy(
            self.config,
            quoter=self.quoter,
            include_bond_analytics=True,
        )
        self.redis_bridge = RedisStreamBridge(redis_url=redis_url)

        self.seq: int = 0
        self.inventories: Dict[str, int] = {sym: 0 for sym in self.market.specs}
        self.pending_fills: Dict[str, FillProposal] = {}
        self.policy = PolicyFeedback()
        self._seen_policy_events: set[str] = set()
        self.last_envelope: Optional[TickEnvelope] = None

        self._clients: Set[WebSocket] = set()
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False

    def reset(self) -> None:
        self.market = MarketSimulator(
            specs=list(self.config.instruments.values()),
            seed=self._seed,
            max_inventory_by_symbol=self.config.max_inventory_by_symbol,
            default_max_inventory=self.config.default_max_inventory,
            mean_reversion_kappa=self.config.mean_reversion_kappa,
        )
        self.chaos = ChaosPipeline(
            seed=self._seed + 1, buffer_maxlen=self.config.chaos_buffer_maxlen
        )
        self.quoter = AvellanedaStoikovQuoter(
            gamma=self.config.gamma,
            kappa=self.config.kappa,
            horizon_years=self.config.horizon_years,
            inv_throttle_ratio=self.config.inv_throttle_ratio,
            inv_soft_skew_ratio=self.config.inv_soft_skew_ratio,
        )
        self.predator = AdversarialPredator(seed=self._seed + 2)
        self.jump_detector = JumpVolatilityDetector(
            vol_ratio_trigger=self.config.jump_vol_ratio_trigger,
            return_zscore_trigger=self.config.jump_return_zscore_trigger,
            pause_ticks=self.config.jump_pause_ticks,
            cooldown_ticks=self.config.jump_cooldown_ticks,
            widen_mult=self.config.jump_widen_mult,
        )
        self.phase3_strategy = Phase3AdaptiveStrategy(
            self.config,
            quoter=self.quoter,
            include_bond_analytics=True,
        )
        self.seq = 0
        self.inventories = {sym: 0 for sym in self.market.specs}
        self.pending_fills.clear()
        self.policy = PolicyFeedback()
        self._seen_policy_events.clear()
        self.last_envelope = None

    def set_strategy_profile(self, profile: str) -> str:
        norm = profile.strip().lower()
        if norm not in ("phase2_baseline", "phase3_adaptive"):
            raise ValueError(f"Unsupported strategy_profile: {profile}")
        self.strategy_profile = norm
        if norm == "phase3_adaptive":
            for sym, qty in self.inventories.items():
                self.phase3_strategy.set_inventory(sym, qty)
        return self.strategy_profile

    def apply_chaos(self, cfg: ChaosConfig) -> None:
        self.chaos.update_config(cfg)

    def inject_shock(self, req: MarketShockRequest) -> Optional[float]:
        st = self.market.states.get(req.symbol)
        if not st:
            return None
        return st.inject_shock(req.bps_jump)

    def apply_policy_feedback(self, fb: PolicyFeedback) -> None:
        if fb.event_id:
            if fb.event_id in self._seen_policy_events:
                return
            self._seen_policy_events.add(fb.event_id)
            if len(self._seen_policy_events) > 2000:
                self._seen_policy_events.clear()

        # Once halted, ignore stale/duplicate non-reset un-halt payloads
        if self.policy.halted and not fb.halted and not fb.reset_authorized:
            return

        self.policy = fb
        for tid in fb.rejected_trade_ids:
            rejected = self.pending_fills.pop(tid, None)
            if rejected is not None and fb.synced_inventories is None:
                if rejected.side == Side.BUY:
                    self.inventories[rejected.symbol] -= rejected.quantity
                else:
                    self.inventories[rejected.symbol] += rejected.quantity

        if fb.synced_inventories is not None:
            for sym, qty in fb.synced_inventories.items():
                if sym in self.inventories:
                    self.inventories[sym] = qty

    def step_once(self, now_ms: Optional[int] = None) -> TickEnvelope:
        ts = now_ms if now_ms is not None else utc_now_ms()
        self.seq += 1

        stepped = self.market.step_all(
            self.tick_interval_sec,
            vol_multiplier=self.chaos.config.vol_multiplier,
        )

        books: List[OrderBookSnapshot] = []
        quotes: List[QuoteEvent] = []
        fill_proposals: List[FillProposal] = []
        mid_prices: Dict[str, float] = {}
        fair_values: Dict[str, float] = {}
        max_lag_ms = 0.0

        for sym, spec in self.market.specs.items():
            st = self.market.states[sym]
            true_fv, est_vol = stepped[sym]
            fair_values[sym] = true_fv

            prev_quote = self.quoter.last_quotes.get(sym)
            pre_book = st.build_l2_book(prev_quote, ts)
            jump_dec = self.jump_detector.observe(
                symbol=sym,
                mid_price=pre_book.mid_price,
                vol_annual=est_vol,
                base_vol_annual=spec.base_vol_annual,
            )

            self.chaos.push_market_tick(sym, true_fv, est_vol, pre_book.imbalance, ts)
            perceived, lag_ms = self.chaos.pop_perceived_tick(sym, ts)
            max_lag_ms = max(max_lag_ms, lag_ms)

            if perceived is None:
                perceived_fv = true_fv
                perceived_vol = est_vol
                perceived_imb = pre_book.imbalance
                perceived_ts = ts
            else:
                perceived_fv = perceived.fair_value
                perceived_vol = perceived.vol_annual
                perceived_imb = perceived.imbalance
                perceived_ts = perceived.source_ts_ms

            if self.strategy_profile == "phase3_adaptive":
                self.phase3_strategy.set_inventory(sym, self.inventories[sym])
                self.phase3_strategy.on_market_data(
                    MarketSnapshot(
                        seq=self.seq,
                        symbol=sym,
                        spec=spec,
                        true_fair_value=true_fv,
                        perceived_fair_value=perceived_fv,
                        mid_price=pre_book.mid_price,
                        vol_annual=perceived_vol,
                        imbalance=perceived_imb,
                        perceived_source_ts_ms=perceived_ts,
                        now_ms=ts,
                        adaptive_spread_mult=self.policy.adaptive_spread_mult,
                        halted=self.policy.halted,
                        freeze_quotes=self.chaos.config.stale_quote_freeze,
                    )
                )
                p3_quote = self.phase3_strategy.quote()
                if p3_quote is None:
                    quote = self.quoter.compute_quote(
                        spec=spec,
                        seq=self.seq,
                        true_fair_value=true_fv,
                        perceived_fair_value=perceived_fv,
                        vol_annual=perceived_vol,
                        inventory=self.inventories[sym],
                        perceived_source_ts_ms=perceived_ts,
                        now_ms=ts,
                        adaptive_spread_mult=max(self.policy.adaptive_spread_mult, 2.5),
                        halted=True,
                        freeze_quotes=self.chaos.config.stale_quote_freeze,
                        imbalance=perceived_imb,
                    )
                else:
                    quote = p3_quote
            else:
                quote = self.quoter.compute_quote(
                    spec=spec,
                    seq=self.seq,
                    true_fair_value=true_fv,
                    perceived_fair_value=perceived_fv,
                    vol_annual=perceived_vol,
                    inventory=self.inventories[sym],
                    perceived_source_ts_ms=perceived_ts,
                    now_ms=ts,
                    adaptive_spread_mult=max(self.policy.adaptive_spread_mult, jump_dec.spread_mult),
                    halted=self.policy.halted or jump_dec.paused,
                    freeze_quotes=self.chaos.config.stale_quote_freeze,
                    imbalance=perceived_imb,
                )
            quotes.append(quote)

            book = st.build_l2_book(quote, ts)
            books.append(book)
            mid_prices[sym] = book.mid_price

            if not self.policy.halted:
                snipe = self.predator.evaluate_and_attack(
                    spec=spec,
                    quote=quote,
                    true_fair_value=true_fv,
                    momentum_bps=st.momentum_bps(),
                    seq=self.seq,
                    now_ms=ts,
                    aggression=self.chaos.config.predator_aggression,
                )
                if snipe is not None:
                    self._register_tentative_fill(snipe, fill_proposals)
                else:
                    noise = self.predator.maybe_generate_noise_fill(
                        spec=spec,
                        quote=quote,
                        true_fair_value=true_fv,
                        seq=self.seq,
                        now_ms=ts,
                        dt_sec=self.tick_interval_sec,
                    )
                    if noise is not None:
                        self._register_tentative_fill(noise, fill_proposals)

        max_pending = self.config.max_pending_fills
        if len(self.pending_fills) > max_pending:
            oldest_keys = list(self.pending_fills.keys())[: len(self.pending_fills) - max_pending]
            for k in oldest_keys:
                self.pending_fills.pop(k, None)

        portfolio_dv01 = compute_portfolio_dv01(self.market.specs, fair_values, self.inventories)
        p3_telemetry = (
            self.phase3_strategy.get_dashboard_telemetry()
            if self.strategy_profile == "phase3_adaptive"
            else None
        )

        env = TickEnvelope(
            config_hash=self.config.config_hash,
            seq=self.seq,
            ts_ms=ts,
            queue_lag_ms=round(max_lag_ms, 3),
            dropped_ticks_delta=self.chaos.consume_dropped_delta(),
            stream_backlog=self.redis_bridge.last_stream_len,
            strategy_profile=self.strategy_profile,
            chaos=self.chaos.config.model_copy(),
            books=books,
            quotes=quotes,
            fill_proposals=fill_proposals,
            mid_prices=mid_prices,
            portfolio_dv01=portfolio_dv01,
            phase3_state=p3_telemetry,
        )
        self.last_envelope = env
        return env

    def _register_tentative_fill(self, fill: FillProposal, out: List[FillProposal]) -> None:
        self.pending_fills[fill.trade_id] = fill
        if fill.side == Side.BUY:
            self.inventories[fill.symbol] += fill.quantity
        else:
            self.inventories[fill.symbol] -= fill.quantity
        if self.strategy_profile == "phase3_adaptive":
            self.phase3_strategy.on_fill(
                StrategyFill(
                    symbol=fill.symbol,
                    side=fill.side,
                    fill_price=fill.fill_price,
                    quantity=fill.quantity,
                    mid_price_at_fill=fill.mid_price_at_fill,
                    counterparty_type=fill.counterparty_type,
                )
            )
        out.append(fill)

    async def start(self) -> None:
        if self._running:
            return
        await self.redis_bridge.connect(self.apply_policy_feedback)
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.redis_bridge.close()

    async def _loop(self) -> None:
        while self._running:
            env = self.step_once()
            if self.redis_bridge.connected:
                await self.redis_bridge.publish_tick(env)

            if self._clients:
                payload = env.model_dump_json()
                dead: List[WebSocket] = []
                for ws in list(self._clients):
                    try:
                        await ws.send_text(payload)
                    except Exception:
                        dead.append(ws)
                for ws in dead:
                    self._clients.discard(ws)
            await asyncio.sleep(self.tick_interval_sec)

    def register_client(self, ws: WebSocket) -> None:
        self._clients.add(ws)

    def unregister_client(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
