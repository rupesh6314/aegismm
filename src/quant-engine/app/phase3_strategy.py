from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from typing import Any, Deque, Dict, Mapping, Optional, Tuple

from .adaptive_quoter import (
    AdaptiveAction,
    AdaptiveQuoteContext,
    AdaptiveQuoteResult,
    AdaptiveQuoter,
    AdaptiveQuoterConfig,
)
from .bond_analytics import compute_bond_risk_metrics
from .config import QuantConfig
from .crash_protection import (
    CrashAndInventoryProtector,
    CrashObservationInput,
    DefensiveAction,
    OrderIntent,
    SymbolProtectionDecision,
    build_calibrated_crash_config,
)
from .latency_monitor import (
    LatencyDecision,
    LatencyExecutionMonitor,
    LatencyHealthState,
    LatencyRecommendation,
    LatencySample,
    LatencyThresholds,
)
from .market_sim import round_to_tick
from .models import InstrumentSpec, QuoteEvent, Side
from .quoter import AvellanedaStoikovQuoter
from .regime_detector import (
    MarketRegime,
    MarketRegimeDetector,
    RegimeDecision,
    RegimeObservation,
    build_calibrated_regime_thresholds,
)
from .strategy import MarketMakingStrategy, MarketSnapshot, StrategyFill
from .toxicity import (
    AdvancedToxicityAnalyzer,
    FillContextObservation,
    LossClassification,
    MarketContextObservation,
    SymbolToxicityAnalysis,
    build_calibrated_toxicity_config,
)


@dataclass(frozen=True)
class Phase3SymbolStatus:
    symbol: str
    regime: str
    regime_confidence: float
    adaptive_action: str
    spread_mult: float
    defensive_action: str
    latency_state: str
    toxicity_class: str
    toxicity_score: float
    toxic_fill_rate: float
    risk_reduction_only: bool


class Phase3AdaptiveStrategy(MarketMakingStrategy):
    """
    Integrated Phase 3 fixed-income market-making strategy (Phases 3B-3G):
      - Phase 3B: Per-instrument calibrated MarketRegimeDetector
      - Phase 3C: AdaptiveQuoter wrapping unmodified AvellanedaStoikovQuoter
      - Phase 3D: Calibrated AdvancedToxicityAnalyzer (label-free, DV01-adjusted)
      - Phase 3E: Calibrated CrashAndInventoryProtector (cascade + DV01 gates)
      - Phase 3F: LatencyExecutionMonitor (causal staleness, clock skew, TTL)
    """

    name = "AegisMM_Phase3"

    def __init__(
        self,
        cfg: QuantConfig,
        *,
        quoter: Optional[AvellanedaStoikovQuoter] = None,
        include_bond_analytics: bool = True,
        max_drawdown_pct: Optional[float] = None,
    ) -> None:
        self.cfg = cfg
        self._include_bond_analytics = include_bond_analytics
        self._base_quoter = quoter or AvellanedaStoikovQuoter(
            gamma=cfg.gamma,
            kappa=cfg.kappa,
            horizon_years=cfg.horizon_years,
            inv_throttle_ratio=cfg.inv_throttle_ratio,
            inv_soft_skew_ratio=cfg.inv_soft_skew_ratio,
        )
        self.regime_detector = MarketRegimeDetector(
            thresholds=build_calibrated_regime_thresholds(cfg.instruments)
        )
        self.adaptive_quoter = AdaptiveQuoter(
            base_quoter=self._base_quoter,
            config=AdaptiveQuoterConfig(
                max_notional_exposure=cfg.max_notional_exposure,
                max_drawdown_pct=max_drawdown_pct if max_drawdown_pct is not None else cfg.max_drawdown_pct,
                max_quote_age_ms=cfg.max_quote_age_ms,
                max_clock_skew_ms=cfg.max_clock_skew_ms,
                inv_soft_ratio=cfg.inv_soft_skew_ratio,
                inv_throttle_ratio=cfg.inv_throttle_ratio,
            ),
            include_bond_analytics=include_bond_analytics,
        )
        self.toxicity_analyzer = AdvancedToxicityAnalyzer(
            config=build_calibrated_toxicity_config(),
            instruments=cfg.instruments,
        )
        self.crash_protector = CrashAndInventoryProtector(
            config=build_calibrated_crash_config(cfg),
            include_bond_analytics=include_bond_analytics,
        )
        self.latency_monitor = LatencyExecutionMonitor(
            thresholds=LatencyThresholds(
                md_age_warn_ms=180.0,
                e2e_warn_ms=220.0,
                md_age_high_ms=340.0,
                e2e_high_ms=360.0,
                max_quote_age_ms=cfg.max_quote_age_ms,
                max_clock_skew_ms=cfg.max_clock_skew_ms,
            )
        )

        self._unit_dv01_cache: Dict[str, float] = {
            s: compute_bond_risk_metrics(spec, spec.ref_price, 0).unit_dv01
            for s, spec in cfg.instruments.items()
        }
        self._shock_pause_rem: Dict[str, int] = {s: 0 for s in cfg.instruments}

        self._inventories: Dict[str, int] = {s: 0 for s in cfg.instruments}
        self._specs: Dict[str, InstrumentSpec] = dict(cfg.instruments)
        self._last_mids: Dict[str, float] = {s: spec.ref_price for s, spec in cfg.instruments.items()}
        self._last_vols: Dict[str, float] = {s: spec.base_vol_annual for s, spec in cfg.instruments.items()}
        self._last_imbs: Dict[str, float] = {s: 0.0 for s in cfg.instruments}
        self._last_spreads: Dict[str, float] = {s: 6.0 for s in cfg.instruments}
        self._last_ages: Dict[str, float] = {s: 0.0 for s in cfg.instruments}
        self._last_moms: Dict[str, float] = {s: 0.0 for s in cfg.instruments}
        self._mid_histories: Dict[str, Deque[float]] = {s: deque(maxlen=6) for s in cfg.instruments}
        self._recent_fills: Dict[str, Deque[Tuple[int, Side]]] = {s: deque(maxlen=32) for s in cfg.instruments}

        self._last_tick_now_ms: Optional[int] = None
        self._last_seq: int = 0
        self._fill_counter: int = 0
        self._current_drawdown_pct: float = 0.0

        self._last_regime_dec: Dict[str, RegimeDecision] = {}
        self._last_crash_dec: Dict[str, SymbolProtectionDecision] = {}
        self._last_latency_dec: Dict[str, LatencyDecision] = {}
        self._last_adapt_res: Dict[str, AdaptiveQuoteResult] = {}
        self._last_tox: Dict[str, SymbolToxicityAnalysis] = {}
        self._last_quote: Optional[QuoteEvent] = None

    def set_inventory(self, symbol: str, qty: int) -> None:
        self._inventories[symbol] = qty

    def get_inventory(self, symbol: str) -> int:
        return self._inventories.get(symbol, 0)

    def set_drawdown_pct(self, dd_pct: float) -> None:
        if math.isfinite(dd_pct) and dd_pct >= 0.0:
            self._current_drawdown_pct = dd_pct

    def _ensure_symbol(self, spec: InstrumentSpec) -> None:
        sym = spec.symbol
        if sym not in self._specs:
            self._specs[sym] = spec
            self._inventories.setdefault(sym, 0)
            self._last_mids.setdefault(sym, spec.ref_price)
            self._last_vols.setdefault(sym, spec.base_vol_annual)
            self._last_imbs.setdefault(sym, 0.0)
            self._last_spreads.setdefault(sym, 6.0)
            self._last_ages.setdefault(sym, 0.0)
            self._last_moms.setdefault(sym, 0.0)
            self._mid_histories.setdefault(sym, deque(maxlen=6))
            self._recent_fills.setdefault(sym, deque(maxlen=32))
            self._unit_dv01_cache[sym] = compute_bond_risk_metrics(spec, spec.ref_price, 0).unit_dv01
            self.toxicity_analyzer.set_instruments(self._specs)

    def on_market_data(self, snapshot: MarketSnapshot) -> None:
        spec = snapshot.spec
        sym = snapshot.symbol
        self._ensure_symbol(spec)
        self._last_seq = max(self._last_seq, snapshot.seq)

        # Causal return & momentum tracking per symbol
        hist = self._mid_histories[sym]
        hist.append(snapshot.mid_price)
        if len(hist) >= 2 and hist[0] > 0.0:
            mom = ((hist[-1] - hist[0]) / hist[0]) * 10000.0
        else:
            mom = 0.0
        self._last_moms[sym] = mom
        self._last_mids[sym] = snapshot.mid_price
        self._last_vols[sym] = snapshot.vol_annual
        self._last_imbs[sym] = snapshot.imbalance

        # Advance toxicity markout probes once per tick timestamp
        if self._last_tick_now_ms is None or snapshot.now_ms > self._last_tick_now_ms:
            self._last_tick_now_ms = snapshot.now_ms
            mkt_ctx = {
                s: MarketContextObservation(
                    vol_annual=self._last_vols.get(s),
                    imbalance=self._last_imbs.get(s),
                    spread_bps=self._last_spreads.get(s, 6.0),
                    baseline_spread_bps=6.0,
                    book_depth=100.0,
                    baseline_book_depth=100.0,
                )
                for s in self._specs
            }
            self.toxicity_analyzer.advance_with_tick(
                now_ms=snapshot.now_ms,
                mid_prices=self._last_mids,
                market_contexts=mkt_ctx,
            )

        inv = self._inventories.get(sym, 0)
        md_age_ms = float(max(0, snapshot.now_ms - snapshot.perceived_source_ts_ms))
        self._last_ages[sym] = md_age_ms
        cur_spread_bps = self._last_spreads.get(sym, 6.0)

        # 1. Phase 3F: Latency Execution Monitor
        lat_dec = self.latency_monitor.observe(
            LatencySample(
                seq=snapshot.seq,
                now_ms=snapshot.now_ms,
                symbol=sym,
                md_source_ts_ms=snapshot.perceived_source_ts_ms,
                md_ingested_ts_ms=snapshot.now_ms,
            )
        )
        self._last_latency_dec[sym] = lat_dec

        # 2. Phase 3E: Crash & Inventory/DV01 Protection
        crash_dec = self.crash_protector.observe_symbol(
            CrashObservationInput(
                spec=spec,
                seq=snapshot.seq,
                now_ms=snapshot.now_ms,
                mid_price=snapshot.mid_price,
                vol_annual=snapshot.vol_annual,
                inventory=inv,
                market_data_age_ms=md_age_ms,
                source_ts_ms=snapshot.perceived_source_ts_ms,
                spread_bps=cur_spread_bps,
                baseline_spread_bps=6.0,
                book_depth=100.0,
                baseline_book_depth=100.0,
                imbalance=snapshot.imbalance,
            )
        )
        self._last_crash_dec[sym] = crash_dec

        # 3. Phase 3D: Toxicity Analysis
        tox_sym = self.toxicity_analyzer.analyze_symbol(sym, now_ms=snapshot.now_ms)
        self._last_tox[sym] = tox_sym

        recent_dq = self._recent_fills[sym]
        recent_all = [s for t_ms, s in recent_dq if snapshot.now_ms - t_ms <= 1500]
        same_side = max(
            sum(1 for s in recent_all if s == Side.BUY),
            sum(1 for s in recent_all if s == Side.SELL),
        )

        # 4. Phase 3B: Online Regime Detection
        unit_dv01_sym = self._unit_dv01_cache.get(sym, 0.05)
        abs_dv01_sym = abs(inv * unit_dv01_sym)
        reg_dec = self.regime_detector.observe(
            RegimeObservation(
                symbol=sym,
                seq=snapshot.seq,
                now_ms=snapshot.now_ms,
                mid_price=snapshot.mid_price,
                vol_annual=snapshot.vol_annual,
                base_vol_annual=spec.base_vol_annual,
                market_data_age_ms=md_age_ms,
                imbalance=snapshot.imbalance,
                spread_bps=cur_spread_bps,
                baseline_spread_bps=6.0,
                book_depth=100.0,
                baseline_book_depth=100.0,
                markout_100_bps=tox_sym.evidence.mean_markout_100_bps,
                markout_500_bps=tox_sym.evidence.mean_markout_500_bps,
                markout_1000_bps=tox_sym.evidence.mean_markout_1000_bps,
                toxic_fill_rate=tox_sym.evidence.toxic_fill_rate
                if tox_sym.evidence.settled_count >= 4
                else None,
                settled_toxic_samples=tox_sym.evidence.settled_count,
                overdue_unsettled_count=tox_sym.evidence.overdue_unsettled_count,
                recent_fill_count=len(recent_all),
                recent_same_side_fills=same_side,
                inventory=inv,
                max_inventory=spec.max_inventory,
                abs_dv01=abs_dv01_sym,
                dv01_budget=5.0,
                momentum_bps=mom,
            )
        )
        self._last_regime_dec[sym] = reg_dec

        # Portfolio exposures across other instruments
        other_gross_notional = 0.0
        port_net_dv01 = 0.0
        port_gross_dv01 = 0.0
        for osym, ospec in self._specs.items():
            oinv = self._inventories.get(osym, 0)
            omid = self._last_mids.get(osym, ospec.ref_price)
            if osym != sym:
                other_gross_notional += abs(oinv * omid)
            odv = oinv * self._unit_dv01_cache.get(osym, 0.05)
            port_net_dv01 += odv
            port_gross_dv01 += abs(odv)

        # 5. Phase 3C: Adaptive Quoter
        adapt_ctx = AdaptiveQuoteContext(
            spec=spec,
            seq=snapshot.seq,
            now_ms=snapshot.now_ms,
            true_fair_value=snapshot.true_fair_value,
            perceived_fair_value=snapshot.perceived_fair_value,
            vol_annual=snapshot.vol_annual,
            perceived_source_ts_ms=snapshot.perceived_source_ts_ms,
            inventory=inv,
            other_symbols_gross_notional=other_gross_notional,
            portfolio_net_dv01=port_net_dv01,
            portfolio_gross_dv01=port_gross_dv01,
            current_drawdown_pct=self._current_drawdown_pct,
            halted=snapshot.halted,
            freeze_quotes=snapshot.freeze_quotes,
            imbalance=snapshot.imbalance,
            spread_bps=cur_spread_bps,
            baseline_spread_bps=6.0,
            book_depth=100.0,
            baseline_book_depth=100.0,
            toxic_fill_rate=tox_sym.evidence.toxic_fill_rate
            if tox_sym.evidence.settled_count >= 4
            else None,
            settled_toxic_samples=tox_sym.evidence.settled_count,
            overdue_unsettled_count=tox_sym.evidence.overdue_unsettled_count,
            toxicity_stale=tox_sym.telemetry_status.value == "STALE_INVALID",
            markout_100_bps=tox_sym.evidence.mean_markout_100_bps,
            markout_500_bps=tox_sym.evidence.mean_markout_500_bps,
            markout_1000_bps=tox_sym.evidence.mean_markout_1000_bps,
            regime_decision=reg_dec,
        )
        adapt_res = self.adaptive_quoter.adapt_quote(adapt_ctx)
        self._last_adapt_res[sym] = adapt_res

        quote = adapt_res.quote
        if abs(crash_dec.diagnostics.tick_return_bps) >= 35.0:
            self._shock_pause_rem[sym] = 2
        if self._shock_pause_rem.get(sym, 0) > 0:
            self._shock_pause_rem[sym] -= 1
            self._last_quote = None
            return
        if quote is None or quote.status == "HALTED":
            self._last_quote = quote
            return

        # 6. Coordinate Phase 3D/3E/3F Spread, Size & Withdrawal Overrides
        bid_px = quote.bid_price
        ask_px = quote.ask_price
        bid_sz = quote.bid_size
        ask_sz = quote.ask_size

        # Apply latency halt / stale withdrawal if monitor overrides
        if lat_dec.recommendation == LatencyRecommendation.EMERGENCY_HALT:
            self._last_quote = None
            return
        if not lat_dec.allow_new_quotes:
            if not lat_dec.allow_risk_reducing or inv == 0:
                self._last_quote = None
                return
            if inv > 0:
                bid_sz = 0
            elif inv < 0:
                ask_sz = 0

        # Apply toxicity-aware asymmetric size & spread multiplier
        extra_spread_ratio = max(
            1.0,
            crash_dec.spread_mult / max(1.0, adapt_res.spread_mult),
            lat_dec.suggested_spread_mult / max(1.0, adapt_res.spread_mult),
            tox_sym.suggested_spread_mult / max(1.0, adapt_res.spread_mult),
        )
        if extra_spread_ratio > 1.01:
            half = 0.5 * (ask_px - bid_px) * extra_spread_ratio
            res_px = quote.reservation_price
            bid_px = round_to_tick(max(spec.tick_size, res_px - half), spec.tick_size)
            ask_px = round_to_tick(max(bid_px + spec.tick_size, res_px + half), spec.tick_size)

        # Apply latency & toxicity side multipliers
        bid_scale = min(lat_dec.suggested_size_mult, tox_sym.suggested_bid_size_mult)
        ask_scale = min(lat_dec.suggested_size_mult, tox_sym.suggested_ask_size_mult)
        if bid_sz > 0:
            bid_sz = max(1, int(round(bid_sz * bid_scale))) if bid_scale > 0.05 else 0
        if ask_sz > 0:
            ask_sz = max(1, int(round(ask_sz * ask_scale))) if ask_scale > 0.05 else 0

        # Enforce Phase 3E CrashAndInventoryProtector order gates on both sides
        if bid_sz > 0:
            v_bid = self.crash_protector.evaluate_proposed_order(
                OrderIntent(symbol=sym, side=Side.BUY, quantity=bid_sz, price=bid_px),
                current_inventory=inv,
                spec=spec,
                other_symbols_gross_notional=other_gross_notional,
                current_drawdown_pct=self._current_drawdown_pct,
                gateway_halted=snapshot.halted,
            )
            bid_sz = v_bid.approved_qty if v_bid.allowed else 0
        if ask_sz > 0:
            v_ask = self.crash_protector.evaluate_proposed_order(
                OrderIntent(symbol=sym, side=Side.SELL, quantity=ask_sz, price=ask_px),
                current_inventory=inv,
                spec=spec,
                other_symbols_gross_notional=other_gross_notional,
                current_drawdown_pct=self._current_drawdown_pct,
                gateway_halted=snapshot.halted,
            )
            ask_sz = v_ask.approved_qty if v_ask.allowed else 0

        if bid_sz == 0 and ask_sz == 0:
            self._last_quote = None
            return

        mid_px = 0.5 * (bid_px + ask_px)
        spread_bps = ((ask_px - bid_px) / max(1e-6, mid_px)) * 10000.0
        # Keep external market-spread baseline in _last_spreads; never feed our own widened quote back into detectors.
        if self._include_bond_analytics:
            bid_ytm = compute_bond_risk_metrics(spec, bid_px, inv).ytm_pct
            ask_ytm = compute_bond_risk_metrics(spec, ask_px, inv).ytm_pct
        else:
            bid_ytm = quote.bid_ytm_pct
            ask_ytm = quote.ask_ytm_pct

        status_val = quote.status
        if bid_sz == 0 or ask_sz == 0 or extra_spread_ratio > 1.05:
            if status_val == "ACTIVE":
                status_val = "THROTTLED"

        self._last_quote = QuoteEvent(
            quote_id=quote.quote_id,
            seq=quote.seq,
            symbol=sym,
            bid_price=bid_px,
            ask_price=ask_px,
            bid_size=bid_sz,
            ask_size=ask_sz,
            bid_ytm_pct=round(bid_ytm, 4),
            ask_ytm_pct=round(ask_ytm, 4),
            fair_ytm_pct=quote.fair_ytm_pct,
            unit_dv01=quote.unit_dv01,
            position_dv01=quote.position_dv01,
            reservation_price=quote.reservation_price,
            fair_value=quote.fair_value,
            perceived_fair_value=quote.perceived_fair_value,
            spread_bps=round(spread_bps, 4),
            inventory=inv,
            volatility_annual=quote.volatility_annual,
            quote_age_ms=quote.quote_age_ms,
            quote_issued_ts_ms=quote.quote_issued_ts_ms,
            status=status_val,
            ts_ms=quote.ts_ms,
        )

    def quote(self) -> Optional[QuoteEvent]:
        return self._last_quote

    def on_fill(self, fill: StrategyFill) -> None:
        sym = fill.symbol
        signed = fill.quantity if fill.side == Side.BUY else -fill.quantity
        self._inventories[sym] = self._inventories.get(sym, 0) + signed

        now_ms = self._last_tick_now_ms if self._last_tick_now_ms is not None else 1_700_000_000_000
        self._fill_counter += 1
        self._recent_fills.setdefault(sym, deque(maxlen=32)).append((now_ms, fill.side))

        spec = self._specs.get(sym)
        base_vol = spec.base_vol_annual if spec is not None else 0.04
        self.toxicity_analyzer.register_fill(
            FillContextObservation(
                trade_id=f"p3fill:{sym}:{self._last_seq}:{self._fill_counter}",
                seq=self._last_seq,
                symbol=sym,
                side=fill.side,
                fill_price=fill.fill_price,
                quantity=fill.quantity,
                fill_ts_ms=now_ms,
                baseline_mids=dict(self._last_mids),
                vol_annual=self._last_vols.get(sym, base_vol),
                base_vol_annual=base_vol,
                imbalance=self._last_imbs.get(sym, 0.0),
                spread_bps=self._last_spreads.get(sym, 6.0),
                baseline_spread_bps=6.0,
                book_depth=100.0,
                baseline_book_depth=100.0,
                quote_age_ms=self._last_ages.get(sym, 0.0),
                momentum_bps=self._last_moms.get(sym, 0.0),
            )
        )

    def get_dashboard_telemetry(self) -> Dict[str, Any]:
        by_symbol: Dict[str, Dict[str, Any]] = {}
        for sym in self._specs:
            reg = self._last_regime_dec.get(sym)
            adapt = self._last_adapt_res.get(sym)
            crash = self._last_crash_dec.get(sym)
            lat = self._last_latency_dec.get(sym)
            tox = self._last_tox.get(sym)
            by_symbol[sym] = {
                "symbol": sym,
                "regime": reg.regime.value if reg else MarketRegime.NORMAL.value,
                "regime_confidence": round(reg.confidence, 4) if reg else 0.5,
                "adaptive_action": adapt.action.value if adapt else AdaptiveAction.STANDARD.value,
                "spread_mult": round(adapt.spread_mult, 4) if adapt else 1.0,
                "defensive_action": crash.action.value if crash else DefensiveAction.NORMAL.value,
                "latency_state": lat.health_state.value if lat else LatencyHealthState.HEALTHY.value,
                "toxicity_class": tox.classification.value if tox else LossClassification.INSUFFICIENT_EVIDENCE.value,
                "toxicity_score": round(tox.toxicity_score, 4) if tox else 0.0,
                "toxic_fill_rate": round(tox.evidence.toxic_fill_rate, 4) if tox else 0.0,
                "risk_reduction_only": bool(adapt.risk_reduction_only) if adapt else False,
            }
        return {
            "strategy_profile": "phase3_adaptive",
            "by_symbol": by_symbol,
        }
