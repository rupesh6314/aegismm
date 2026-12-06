from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Deque, Dict, List, Mapping, Optional, Set, Tuple

from .bond_analytics import compute_bond_risk_metrics
from .models import InstrumentSpec, Side


def compute_markout_bps(side: Side, fill_price: float, future_mid: float) -> float:
    if (
        not math.isfinite(fill_price)
        or not math.isfinite(future_mid)
        or fill_price <= 0.0
        or future_mid <= 0.0
    ):
        return 0.0
    if side == Side.BUY:
        raw = ((future_mid - fill_price) / fill_price) * 10000.0
    else:
        raw = ((fill_price - future_mid) / fill_price) * 10000.0
    return round(raw, 4)


def compute_dv01_normalized_expected_move_bps(
    symbol: str,
    baseline_mids: Mapping[str, float],
    current_mids: Mapping[str, float],
    durations_by_symbol: Mapping[str, float],
) -> Optional[float]:
    """
    Exact Python parity counterpart to TS RegretTracker's DV01/Modified-Duration normalization:
      implied_yield_shift_bps = sum_{j != i}(D_j * (-r_j)) / sum_{j != i}(D_j^2)
      expected_price_ret_bps  = -D_i * implied_yield_shift_bps
    """
    target_dur = max(0.25, float(durations_by_symbol.get(symbol, 1.0)))
    weighted_num = 0.0
    weighted_den = 0.0
    count = 0

    for peer_sym, base_px in baseline_mids.items():
        if peer_sym == symbol or not math.isfinite(base_px) or base_px <= 0.0:
            continue
        curr_px = current_mids.get(peer_sym)
        if curr_px is None or not math.isfinite(curr_px) or curr_px <= 0.0:
            continue
        ret_bps = ((curr_px - base_px) / base_px) * 10000.0
        peer_dur = max(0.25, float(durations_by_symbol.get(peer_sym, 1.0)))
        weighted_num += peer_dur * -ret_bps
        weighted_den += peer_dur * peer_dur
        count += 1

    if count == 0 or weighted_den <= 1e-12:
        return None
    implied_yield_shift_bps = weighted_num / weighted_den
    return -target_dur * implied_yield_shift_bps


@dataclass
class _PendingProbe:
    trade_id: str
    seq: int
    symbol: str
    side: Side
    fill_price: float
    quantity: int
    fill_ts_ms: int
    baseline_peer_mids: Dict[str, float] = field(default_factory=dict)
    mid_100: Optional[float] = None
    mid_500: Optional[float] = None
    mid_1000: Optional[float] = None
    markout_100_bps: Optional[float] = None
    markout_500_bps: Optional[float] = None
    markout_1000_bps: Optional[float] = None
    idiosyncratic_500_bps: Optional[float] = None
    is_toxic: bool = False
    status: str = "PENDING"


@dataclass(frozen=True)
class RollingToxicitySnapshot:
    toxic_fill_rate: float
    settled_count: int
    overdue_unsettled_count: int
    expired_orphan_count: int
    telemetry_stale: bool
    stale_symbols: Tuple[str, ...]


class ToxicityTracker:
    """
    Python 1-to-1 parity counterpart to TypeScript RegretTracker:
    - Preserves +100ms, +500ms, +1000ms markouts & 1.5 bps threshold
    - DV01/Modified-Duration normalized peer curve adjustment
    - +1000ms transient noise reversion filter
    - Per-symbol stale isolation, orphan expiry (5000ms), and newest-first rolling window
    """

    def __init__(
        self,
        *,
        toxic_threshold_bps: float = 1.5,
        instruments: Optional[Mapping[str, InstrumentSpec]] = None,
        overdue_threshold_ms: int = 1500,
        expiry_threshold_ms: int = 5000,
    ) -> None:
        self.toxic_threshold_bps = toxic_threshold_bps
        self.overdue_threshold_ms = overdue_threshold_ms
        self.expiry_threshold_ms = expiry_threshold_ms
        self._durations: Dict[str, float] = {}
        if instruments:
            self.set_instruments(instruments)
        self._pending: Dict[str, _PendingProbe] = {}
        self._settled: List[_PendingProbe] = []
        self._seen_trade_ids: Set[str] = set()
        self._seen_trade_order: Deque[str] = deque()
        self._max_dedup_ids: int = 2000
        self.duplicate_fill_count: int = 0
        self._invalid_symbols: Set[str] = set()
        self.expired_orphan_count: int = 0

    def set_instruments(self, instruments: Mapping[str, InstrumentSpec]) -> None:
        out: Dict[str, float] = {}
        for sym, spec in instruments.items():
            metrics = compute_bond_risk_metrics(spec, spec.ref_price, 0)
            out[sym] = metrics.modified_duration
        self._durations = out

    def register_fill(
        self,
        *,
        trade_id: str,
        seq: int,
        symbol: str,
        side: Side,
        fill_price: float,
        quantity: int,
        fill_ts_ms: int,
        baseline_mids: Mapping[str, float],
    ) -> None:
        if trade_id in self._seen_trade_ids:
            self.duplicate_fill_count += 1
            return
        self._seen_trade_ids.add(trade_id)
        self._seen_trade_order.append(trade_id)
        if len(self._seen_trade_order) > self._max_dedup_ids:
            oldest = self._seen_trade_order.popleft()
            self._seen_trade_ids.discard(oldest)
        clean_base = {
            s: float(px)
            for s, px in baseline_mids.items()
            if isinstance(px, (int, float)) and math.isfinite(px) and px > 0.0
        }
        self._pending[trade_id] = _PendingProbe(
            trade_id=trade_id,
            seq=seq,
            symbol=symbol,
            side=side,
            fill_price=fill_price,
            quantity=quantity,
            fill_ts_ms=fill_ts_ms,
            baseline_peer_mids=clean_base,
        )

    def advance_with_tick(self, now_ms: int, mid_prices: Mapping[str, float]) -> List[Tuple[str, bool]]:
        updates: List[Tuple[str, bool]] = []
        for sym, px in mid_prices.items():
            if not isinstance(px, (int, float)) or not math.isfinite(px) or px <= 0.0:
                self._invalid_symbols.add(sym)
            else:
                self._invalid_symbols.discard(sym)

        for tid, probe in list(self._pending.items()):
            elapsed = now_ms - probe.fill_ts_ms
            curr = mid_prices.get(probe.symbol)
            if curr is not None and (not isinstance(curr, (int, float)) or not math.isfinite(curr) or curr <= 0.0):
                if elapsed >= self.expiry_threshold_ms:
                    self._pending.pop(tid, None)
                    self.expired_orphan_count += 1
                continue
            if curr is None:
                if elapsed >= self.expiry_threshold_ms:
                    self._pending.pop(tid, None)
                    self.expired_orphan_count += 1
                continue

            changed = False
            if probe.mid_100 is None and elapsed >= 100:
                probe.mid_100 = curr
                probe.markout_100_bps = compute_markout_bps(probe.side, probe.fill_price, curr)
                probe.status = "PARTIAL"
                changed = True

            if probe.mid_500 is None and elapsed >= 500:
                probe.mid_500 = curr
                probe.markout_500_bps = compute_markout_bps(probe.side, probe.fill_price, curr)
                exp_move = compute_dv01_normalized_expected_move_bps(
                    probe.symbol, probe.baseline_peer_mids, mid_prices, self._durations
                )
                signed_exp = 0.0 if exp_move is None else (exp_move if probe.side == Side.BUY else -exp_move)
                excess_500 = probe.markout_500_bps - signed_exp
                probe.idiosyncratic_500_bps = round(excess_500, 4)
                probe.is_toxic = excess_500 < -self.toxic_threshold_bps
                probe.status = "PARTIAL"
                changed = True

            if probe.mid_1000 is None and elapsed >= 1000:
                probe.mid_1000 = curr
                probe.markout_1000_bps = compute_markout_bps(probe.side, probe.fill_price, curr)
                exp_1000 = compute_dv01_normalized_expected_move_bps(
                    probe.symbol, probe.baseline_peer_mids, mid_prices, self._durations
                )
                signed_1000 = 0.0 if exp_1000 is None else (exp_1000 if probe.side == Side.BUY else -exp_1000)
                excess_1000 = probe.markout_1000_bps - signed_1000
                if (
                    probe.is_toxic
                    and probe.idiosyncratic_500_bps is not None
                    and probe.idiosyncratic_500_bps > -self.toxic_threshold_bps * 2.0
                    and excess_1000 >= 0.0
                ):
                    probe.is_toxic = False
                elif not probe.is_toxic and excess_1000 < -self.toxic_threshold_bps:
                    probe.is_toxic = True
                probe.status = "SETTLED"
                changed = True

            if changed:
                updates.append((tid, probe.is_toxic))
                if probe.status == "SETTLED":
                    self._pending.pop(tid, None)
                    self._settled.append(probe)
                    self._settled.sort(key=lambda p: (p.fill_ts_ms, p.seq, p.trade_id), reverse=True)
                    if len(self._settled) > 250:
                        del self._settled[250:]
        return updates

    def get_rolling_metrics(
        self,
        *,
        window_size: int = 30,
        now_ms: Optional[int] = None,
        min_samples: int = 8,
    ) -> RollingToxicitySnapshot:
        overdue_cnt = 0
        stale_syms: Set[str] = set(self._invalid_symbols)

        if now_ms is not None:
            for tid, p in list(self._pending.items()):
                elapsed = now_ms - p.fill_ts_ms
                if p.mid_500 is None:
                    if elapsed >= self.expiry_threshold_ms:
                        self._pending.pop(tid, None)
                        self.expired_orphan_count += 1
                    elif elapsed >= self.overdue_threshold_ms:
                        overdue_cnt += 1
                        stale_syms.add(p.symbol)

        pending_eval = [p for p in self._pending.values() if p.markout_500_bps is not None]
        combined = sorted(
            pending_eval + self._settled,
            key=lambda p: (p.fill_ts_ms, p.seq, p.trade_id),
            reverse=True,
        )[:window_size]

        telemetry_stale = overdue_cnt >= min_samples or len(self._invalid_symbols) >= min_samples
        if not combined:
            return RollingToxicitySnapshot(
                toxic_fill_rate=0.0,
                settled_count=0,
                overdue_unsettled_count=overdue_cnt,
                expired_orphan_count=self.expired_orphan_count,
                telemetry_stale=telemetry_stale,
                stale_symbols=tuple(sorted(stale_syms)),
            )
        toxic_cnt = sum(1 for p in combined if p.is_toxic)
        return RollingToxicitySnapshot(
            toxic_fill_rate=round(toxic_cnt / len(combined), 4),
            settled_count=len(combined),
            overdue_unsettled_count=overdue_cnt,
            expired_orphan_count=self.expired_orphan_count,
            telemetry_stale=telemetry_stale,
            stale_symbols=tuple(sorted(stale_syms)),
        )


# =============================================================================
# Phase 3D — Causal Multi-Signal Advanced Toxicity & Adverse-Selection Defense
# =============================================================================


class LossClassification(str, Enum):
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    GENUINE_ADVERSE_SELECTION = "GENUINE_ADVERSE_SELECTION"
    VOLATILITY_DRIVEN_LOSS = "VOLATILITY_DRIVEN_LOSS"
    NORMAL_INVENTORY_MTM = "NORMAL_INVENTORY_MTM"
    RANDOM_NOISE = "RANDOM_NOISE"


class ToxicityTelemetryStatus(str, Enum):
    HEALTHY = "HEALTHY"
    PARTIAL = "PARTIAL"
    INSUFFICIENT = "INSUFFICIENT"
    DEGRADED_OVERDUE = "DEGRADED_OVERDUE"
    STALE_INVALID = "STALE_INVALID"


class RecommendedToxicityAction(str, Enum):
    NONE = "NONE"
    MONITOR_CAUTION = "MONITOR_CAUTION"
    WIDEN_QUOTES = "WIDEN_QUOTES"
    SELECTIVE_THROTTLE = "SELECTIVE_THROTTLE"
    PAUSE_OR_UNWIND = "PAUSE_OR_UNWIND"


def _clamp01(x: float) -> float:
    if not math.isfinite(x):
        return 0.0
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x


def _ramp(value: float, low: float, high: float) -> float:
    if not math.isfinite(value):
        return 0.0
    if high <= low:
        return 1.0 if value >= high else 0.0
    return _clamp01((value - low) / (high - low))


@dataclass(frozen=True)
class ToxicityAnalyzerConfig:
    """Configurable thresholds & bounds for causal multi-signal toxicity analysis."""

    toxic_threshold_bps: float = 1.5
    min_samples: int = 8
    window_size: int = 30
    max_history_per_symbol: int = 120
    max_dedup_ids: int = 2000
    overdue_threshold_ms: int = 1500
    expiry_threshold_ms: int = 5000
    sim_500ms_dt_years: float = (0.5 * 60.0) / (252.0 * 6.5 * 3600.0)
    min_horizon_vol_bps: float = 1.0
    vol_z_adverse_threshold: float = 1.25
    vol_z_extreme_threshold: float = 2.40
    vol_elevated_ratio: float = 1.65
    cluster_window_ms: int = 1500
    cluster_count_warn: int = 2
    cluster_count_high: int = 5
    predator_age_warn_ms: float = 75.0
    predator_age_high_ms: float = 250.0
    warn_toxicity_score: float = 0.35
    crit_toxicity_score: float = 0.65
    stale_overdue_limit: int = 4


@dataclass(frozen=True)
class FillContextObservation:
    """
    Observable market context captured strictly at fill execution time (causal).
    Never uses future prices or relies solely on simulated counterparty labels.
    """

    trade_id: str
    seq: int
    symbol: str
    side: Side
    fill_price: float
    quantity: int
    fill_ts_ms: int
    baseline_mids: Mapping[str, float]
    vol_annual: Optional[float] = None
    base_vol_annual: Optional[float] = None
    imbalance: float = 0.0
    spread_bps: Optional[float] = None
    baseline_spread_bps: float = 6.0
    book_depth: Optional[float] = None
    baseline_book_depth: float = 100.0
    quote_age_ms: float = 0.0
    momentum_bps: float = 0.0


@dataclass(frozen=True)
class MarketContextObservation:
    """Optional real-time market microstructure context per tick."""

    vol_annual: Optional[float] = None
    imbalance: Optional[float] = None
    spread_bps: Optional[float] = None
    baseline_spread_bps: float = 6.0
    book_depth: Optional[float] = None
    baseline_book_depth: float = 100.0


@dataclass
class _AdvancedProbe:
    obs: FillContextObservation
    clean_base: Dict[str, float]
    vol_annual_eff: float
    vol_ratio_eff: float
    horizon_vol_500_bps: float
    imb_against_score: float
    predator_pre_score: float
    liq_det_score: float
    cluster_score: float
    mid_100: Optional[float] = None
    mid_500: Optional[float] = None
    mid_1000: Optional[float] = None
    markout_100_bps: Optional[float] = None
    markout_500_bps: Optional[float] = None
    markout_1000_bps: Optional[float] = None
    excess_500_bps: Optional[float] = None
    excess_1000_bps: Optional[float] = None
    excess_z_500: Optional[float] = None
    continuation_score: float = 0.0
    fill_adverse_score: float = 0.0
    fill_class: LossClassification = LossClassification.INSUFFICIENT_EVIDENCE
    is_adverse: bool = False
    status: str = "PENDING"


@dataclass(frozen=True)
class ToxicityEvidence:
    settled_count: int
    pending_count: int
    overdue_unsettled_count: int
    expired_orphan_count: int
    duplicate_fills_ignored: int
    toxic_fill_rate: float
    mean_markout_100_bps: Optional[float]
    mean_markout_500_bps: Optional[float]
    mean_markout_1000_bps: Optional[float]
    mean_excess_500_bps: Optional[float]
    mean_excess_z_500: Optional[float]
    vol_normalized_ratio: float
    imbalance_alignment_score: float
    fill_cluster_score: float
    predator_evidence_score: float
    post_fill_continuation_score: float
    liquidity_deterioration_score: float
    adverse_selection_count: int
    volatility_loss_count: int
    macro_mtm_count: int
    noise_count: int


@dataclass(frozen=True)
class SymbolToxicityAnalysis:
    symbol: str
    now_ms: int
    toxicity_score: float
    confidence: float
    classification: LossClassification
    telemetry_status: ToxicityTelemetryStatus
    recommended_action: RecommendedToxicityAction
    suggested_spread_mult: float
    suggested_bid_size_mult: float
    suggested_ask_size_mult: float
    evidence: ToxicityEvidence
    explanation: str


@dataclass(frozen=True)
class PortfolioToxicitySummary:
    now_ms: int
    max_toxicity_score: float
    mean_toxicity_score: float
    healthy_symbol_count: int
    stale_symbols: Tuple[str, ...]
    degraded_symbols: Tuple[str, ...]
    adverse_symbols: Tuple[str, ...]
    by_symbol: Dict[str, SymbolToxicityAnalysis]
    recommended_action: RecommendedToxicityAction
    explanation: str


@dataclass
class _SymbolAdvState:
    pending: Dict[str, _AdvancedProbe] = field(default_factory=dict)
    settled: Deque[_AdvancedProbe] = field(default_factory=lambda: deque(maxlen=120))
    recent_fill_meta: Deque[Tuple[int, Side]] = field(default_factory=lambda: deque(maxlen=64))
    seen_ids: Set[str] = field(default_factory=set)
    seen_order: Deque[str] = field(default_factory=lambda: deque(maxlen=2000))
    duplicate_count: int = 0
    expired_orphans: int = 0
    ewma_vol_annual: Optional[float] = None
    ewma_base_vol_ratio: float = 1.0
    latest_liq_det: float = 0.0
    latest_imb: float = 0.0
    invalid_telemetry: bool = False


class AdvancedToxicityAnalyzer:
    """
    Phase 3D causal, per-symbol isolated multi-signal toxicity analyzer.

    Distinguishes genuine adverse selection from ordinary market-making losses,
    macro DV01-parallel yield-curve MTM moves, elevated volatility noise, and
    uncertain/insufficient telemetry without relying on counterparty labels or future data.
    """

    def __init__(
        self,
        *,
        instruments: Optional[Mapping[str, InstrumentSpec]] = None,
        config: Optional[ToxicityAnalyzerConfig] = None,
    ) -> None:
        self.config = config or ToxicityAnalyzerConfig()
        self._instruments: Dict[str, InstrumentSpec] = dict(instruments) if instruments else {}
        self._durations: Dict[str, float] = {}
        if self._instruments:
            self.set_instruments(self._instruments)
        self._symbols: Dict[str, _SymbolAdvState] = {}
        self._sqrt_dt500 = math.sqrt(max(1e-12, self.config.sim_500ms_dt_years))

    def set_instruments(self, instruments: Mapping[str, InstrumentSpec]) -> None:
        self._instruments = dict(instruments)
        out: Dict[str, float] = {}
        for sym, spec in instruments.items():
            metrics = compute_bond_risk_metrics(spec, spec.ref_price, 0)
            out[sym] = metrics.modified_duration
        self._durations = out

    def reset(self, symbol: Optional[str] = None) -> None:
        if symbol is None:
            self._symbols.clear()
        else:
            self._symbols.pop(symbol, None)

    def _state(self, symbol: str) -> _SymbolAdvState:
        st = self._symbols.get(symbol)
        if st is None:
            st = _SymbolAdvState(
                settled=deque(maxlen=max(10, self.config.max_history_per_symbol)),
                seen_order=deque(maxlen=max(100, self.config.max_dedup_ids)),
            )
            self._symbols[symbol] = st
        return st

    def register_fill(self, obs: FillContextObservation) -> bool:
        """
        Register an executed fill causally. Returns False if rejected as duplicate or non-finite.
        """
        st = self._state(obs.symbol)
        if obs.trade_id in st.seen_ids:
            st.duplicate_count += 1
            return False

        if (
            not math.isfinite(obs.fill_price)
            or obs.fill_price <= 0.0
            or obs.quantity <= 0
            or not math.isfinite(obs.quote_age_ms)
            or obs.quote_age_ms < 0.0
        ):
            st.invalid_telemetry = True
            return False

        if len(st.seen_order) == st.seen_order.maxlen and st.seen_order:
            evicted = st.seen_order[0]
            st.seen_ids.discard(evicted)
        st.seen_order.append(obs.trade_id)
        st.seen_ids.add(obs.trade_id)

        spec = self._instruments.get(obs.symbol)
        base_vol = obs.base_vol_annual if (obs.base_vol_annual is not None and math.isfinite(obs.base_vol_annual) and obs.base_vol_annual > 0.0) else (
            spec.base_vol_annual if spec is not None else 0.045
        )
        raw_vol = obs.vol_annual if (obs.vol_annual is not None and math.isfinite(obs.vol_annual) and obs.vol_annual > 0.0) else (
            st.ewma_vol_annual if st.ewma_vol_annual is not None else base_vol
        )
        raw_ratio = raw_vol / max(1e-6, base_vol)
        # Slow adaptive baseline per instrument (clipped to avoid outlier distortion)
        if raw_ratio < st.ewma_base_vol_ratio * 2.2:
            st.ewma_base_vol_ratio = 0.96 * st.ewma_base_vol_ratio + 0.04 * max(0.5, raw_ratio)
        st.ewma_vol_annual = raw_vol if st.ewma_vol_annual is None else (0.75 * st.ewma_vol_annual + 0.25 * raw_vol)
        norm_vol_ratio = raw_ratio / max(0.5, st.ewma_base_vol_ratio)
        horizon_vol_500 = max(self.config.min_horizon_vol_bps, raw_vol * self._sqrt_dt500 * 10000.0)

        # Fill clustering in sliding time window (bounded)
        burst_cnt = 0
        same_side_cnt = 0
        for prev_ts, prev_side in st.recent_fill_meta:
            if 0 <= (obs.fill_ts_ms - prev_ts) <= self.config.cluster_window_ms:
                burst_cnt += 1
                if prev_side == obs.side:
                    same_side_cnt += 1
        st.recent_fill_meta.append((obs.fill_ts_ms, obs.side))
        cluster_score = max(
            _ramp(float(same_side_cnt + 1), float(self.config.cluster_count_warn), float(self.config.cluster_count_high)),
            0.75 * _ramp(float(burst_cnt + 1), float(self.config.cluster_count_warn + 1), float(self.config.cluster_count_high + 2)),
        )

        # Order-book imbalance aligned AGAINST maker fill (BUY filled on negative imbalance, SELL on positive)
        signed_imb = obs.imbalance if math.isfinite(obs.imbalance) else 0.0
        imb_against = _ramp(-signed_imb if obs.side == Side.BUY else signed_imb, 0.20, 0.80)

        # Liquidity deterioration at execution
        sp_score = 0.0
        if obs.spread_bps is not None and math.isfinite(obs.spread_bps) and obs.spread_bps >= 0.0:
            sp_score = _ramp(obs.spread_bps / max(0.5, obs.baseline_spread_bps), 1.4, 3.0)
        dp_score = 0.0
        if obs.book_depth is not None and math.isfinite(obs.book_depth) and obs.book_depth >= 0.0:
            dp_ratio = obs.book_depth / max(1.0, obs.baseline_book_depth)
            dp_score = _clamp01((0.75 - dp_ratio) / 0.50)
        liq_det = _clamp01(0.55 * max(sp_score, dp_score) + 0.45 * 0.5 * (sp_score + dp_score))

        # Observable predator signature (stale quote age + directional momentum against fill + adverse imb)
        age_s = _ramp(obs.quote_age_ms, self.config.predator_age_warn_ms, self.config.predator_age_high_ms)
        mom_against = -obs.momentum_bps if obs.side == Side.BUY else obs.momentum_bps
        mom_s = _ramp(mom_against if math.isfinite(obs.momentum_bps) else 0.0, 4.0, 22.0)
        pred_pre = _clamp01(0.45 * age_s + 0.35 * max(imb_against, mom_s) + 0.20 * min(1.0, age_s + mom_s) * 0.5)

        clean_base = {
            s: float(px)
            for s, px in obs.baseline_mids.items()
            if isinstance(px, (int, float)) and math.isfinite(px) and px > 0.0
        }
        st.pending[obs.trade_id] = _AdvancedProbe(
            obs=obs,
            clean_base=clean_base,
            vol_annual_eff=raw_vol,
            vol_ratio_eff=norm_vol_ratio,
            horizon_vol_500_bps=horizon_vol_500,
            imb_against_score=imb_against,
            predator_pre_score=pred_pre,
            liq_det_score=liq_det,
            cluster_score=cluster_score,
        )
        return True

    def advance_with_tick(
        self,
        *,
        now_ms: int,
        mid_prices: Mapping[str, float],
        market_contexts: Optional[Mapping[str, MarketContextObservation]] = None,
    ) -> List[str]:
        """
        Advance pending probes strictly causally with current tick mid prices and optional market microstructure.
        Returns sorted list of trade_ids updated on this tick.
        """
        cfg = self.config
        updated: List[str] = []

        for sym, px in mid_prices.items():
            st = self._state(sym)
            if not isinstance(px, (int, float)) or not math.isfinite(px) or px <= 0.0:
                st.invalid_telemetry = True
            else:
                st.invalid_telemetry = False

            if market_contexts and sym in market_contexts:
                mc = market_contexts[sym]
                if mc.vol_annual is not None and math.isfinite(mc.vol_annual) and mc.vol_annual > 0.0:
                    st.ewma_vol_annual = mc.vol_annual if st.ewma_vol_annual is None else (0.75 * st.ewma_vol_annual + 0.25 * mc.vol_annual)
                if mc.imbalance is not None and math.isfinite(mc.imbalance):
                    st.latest_imb = max(-1.0, min(1.0, mc.imbalance))
                sp_r = (
                    _ramp(mc.spread_bps / max(0.5, mc.baseline_spread_bps), 1.4, 3.0)
                    if mc.spread_bps is not None and math.isfinite(mc.spread_bps)
                    else 0.0
                )
                dp_r = (
                    _clamp01((0.75 - (mc.book_depth / max(1.0, mc.baseline_book_depth))) / 0.50)
                    if mc.book_depth is not None and math.isfinite(mc.book_depth)
                    else 0.0
                )
                st.latest_liq_det = _clamp01(max(sp_r, dp_r))

        for sym, st in self._symbols.items():
            curr = mid_prices.get(sym)
            for tid, probe in list(st.pending.items()):
                elapsed = now_ms - probe.obs.fill_ts_ms
                if elapsed < 0:
                    # Strictly causal: ignore future/pre-fill probes
                    continue
                if curr is None or not isinstance(curr, (int, float)) or not math.isfinite(curr) or curr <= 0.0:
                    if elapsed >= cfg.expiry_threshold_ms:
                        st.pending.pop(tid, None)
                        st.expired_orphans += 1
                    continue

                changed = False
                if probe.mid_100 is None and elapsed >= 100:
                    probe.mid_100 = curr
                    probe.markout_100_bps = compute_markout_bps(probe.obs.side, probe.obs.fill_price, curr)
                    probe.status = "PARTIAL"
                    changed = True

                if probe.mid_500 is None and elapsed >= 500:
                    probe.mid_500 = curr
                    m500 = compute_markout_bps(probe.obs.side, probe.obs.fill_price, curr)
                    probe.markout_500_bps = m500
                    exp_500 = compute_dv01_normalized_expected_move_bps(
                        sym, probe.clean_base, mid_prices, self._durations
                    )
                    signed_exp = 0.0 if exp_500 is None else (exp_500 if probe.obs.side == Side.BUY else -exp_500)
                    excess_500 = m500 - signed_exp
                    probe.excess_500_bps = round(excess_500, 4)
                    probe.excess_z_500 = round(excess_500 / max(cfg.min_horizon_vol_bps, probe.horizon_vol_500_bps), 4)
                    self._classify_probe(probe=probe, raw_500=m500, signed_expected_500=signed_exp, excess_1000=None)
                    probe.status = "PARTIAL"
                    changed = True

                if probe.mid_1000 is None and elapsed >= 1000:
                    probe.mid_1000 = curr
                    m1000 = compute_markout_bps(probe.obs.side, probe.obs.fill_price, curr)
                    probe.markout_1000_bps = m1000
                    exp_1000 = compute_dv01_normalized_expected_move_bps(
                        sym, probe.clean_base, mid_prices, self._durations
                    )
                    signed_exp1000 = 0.0 if exp_1000 is None else (exp_1000 if probe.obs.side == Side.BUY else -exp_1000)
                    excess_1000 = m1000 - signed_exp1000
                    probe.excess_1000_bps = round(excess_1000, 4)

                    exp_500_saved = 0.0
                    if probe.markout_500_bps is not None and probe.excess_500_bps is not None:
                        exp_500_saved = probe.markout_500_bps - probe.excess_500_bps
                    self._classify_probe(
                        probe=probe,
                        raw_500=probe.markout_500_bps if probe.markout_500_bps is not None else m1000,
                        signed_expected_500=exp_500_saved,
                        excess_1000=excess_1000,
                    )
                    probe.status = "SETTLED"
                    changed = True
                    st.pending.pop(tid, None)
                    st.settled.append(probe)
                    # Maintain strictly newest-first bounded history
                    ordered = sorted(
                        st.settled,
                        key=lambda p: (p.obs.fill_ts_ms, p.obs.seq, p.obs.trade_id),
                        reverse=True,
                    )
                    st.settled = deque(ordered, maxlen=cfg.max_history_per_symbol)

                if changed:
                    updated.append(tid)

        return sorted(updated)

    def _classify_probe(
        self,
        *,
        probe: _AdvancedProbe,
        raw_500: float,
        signed_expected_500: float,
        excess_1000: Optional[float],
    ) -> None:
        cfg = self.config
        ex500 = probe.excess_500_bps if probe.excess_500_bps is not None else raw_500
        z500 = probe.excess_z_500 if probe.excess_z_500 is not None else (ex500 / max(cfg.min_horizon_vol_bps, probe.horizon_vol_500_bps))

        # Path continuation score: negative 100ms + worsening/persistent 500ms/1000ms
        m100 = probe.markout_100_bps
        cont = 0.0
        if ex500 < -cfg.toxic_threshold_bps:
            if m100 is not None and m100 < -0.5 and ex500 <= m100:
                cont += 0.50
            if excess_1000 is not None and excess_1000 <= ex500 * 0.7:
                cont += 0.50
            elif excess_1000 is None:
                cont += 0.25
        probe.continuation_score = _clamp01(cont)

        # Transient mean-reversion bounce filter
        reverted_noise = (
            excess_1000 is not None
            and excess_1000 >= 0.0
            and abs(ex500) < cfg.toxic_threshold_bps * 2.0
            and z500 > -cfg.vol_z_extreme_threshold
        )

        # Macro yield-curve shift (DV01-normalized peer adjustment explains the move)
        if (
            abs(raw_500) >= cfg.toxic_threshold_bps
            and abs(signed_expected_500) >= 0.55 * abs(raw_500)
            and abs(ex500) < cfg.toxic_threshold_bps
        ):
            probe.is_adverse = False
            probe.fill_adverse_score = 0.05
            probe.fill_class = LossClassification.NORMAL_INVENTORY_MTM
            return

        if reverted_noise or ex500 >= -0.75 * cfg.toxic_threshold_bps:
            probe.is_adverse = False
            probe.fill_adverse_score = _clamp01(0.15 * probe.imb_against_score + 0.10 * probe.cluster_score)
            probe.fill_class = LossClassification.RANDOM_NOISE
            return

        # Microstructure corroboration vector (label-free!)
        micro_corrob = _clamp01(
            0.30 * probe.continuation_score
            + 0.25 * probe.imb_against_score
            + 0.20 * probe.cluster_score
            + 0.15 * probe.predator_pre_score
            + 0.10 * probe.liq_det_score
        )
        strong_signal_cnt = sum(
            1
            for s in (
                probe.continuation_score,
                probe.imb_against_score,
                probe.cluster_score,
                probe.predator_pre_score,
                probe.liq_det_score,
            )
            if s >= 0.35
        )

        # Genuine adverse selection vs Volatility-driven random loss
        adverse_z = _ramp(-z500, cfg.vol_z_adverse_threshold * 0.75, cfg.vol_z_extreme_threshold)
        raw_adv_score = _clamp01(0.55 * adverse_z + 0.45 * micro_corrob)

        if z500 <= -cfg.vol_z_extreme_threshold and (excess_1000 is None or excess_1000 < -0.5 * cfg.toxic_threshold_bps):
            probe.is_adverse = True
            probe.fill_adverse_score = max(0.70, raw_adv_score)
            probe.fill_class = LossClassification.GENUINE_ADVERSE_SELECTION
        elif z500 <= -cfg.vol_z_adverse_threshold and (strong_signal_cnt >= 1 or micro_corrob >= 0.32):
            probe.is_adverse = True
            probe.fill_adverse_score = max(0.50, raw_adv_score)
            probe.fill_class = LossClassification.GENUINE_ADVERSE_SELECTION
        elif probe.vol_ratio_eff >= cfg.vol_elevated_ratio and -z500 < cfg.vol_z_extreme_threshold:
            probe.is_adverse = False
            probe.fill_adverse_score = min(0.35, raw_adv_score)
            probe.fill_class = LossClassification.VOLATILITY_DRIVEN_LOSS
        else:
            probe.is_adverse = False
            probe.fill_adverse_score = min(0.30, raw_adv_score)
            probe.fill_class = LossClassification.RANDOM_NOISE

    def analyze_symbol(self, symbol: str, *, now_ms: int) -> SymbolToxicityAnalysis:
        """
        Produce independent, isolated symbol toxicity analysis, evidence, telemetry status,
        and recommended defensive action (not coupled directly to live execution).
        """
        cfg = self.config
        st = self._state(symbol)

        overdue = 0
        for tid, p in list(st.pending.items()):
            elapsed = now_ms - p.obs.fill_ts_ms
            if p.mid_500 is None:
                if elapsed >= cfg.expiry_threshold_ms:
                    st.pending.pop(tid, None)
                    st.expired_orphans += 1
                elif elapsed >= cfg.overdue_threshold_ms:
                    overdue += 1

        eval_probes = sorted(
            [p for p in st.pending.values() if p.markout_500_bps is not None] + list(st.settled),
            key=lambda p: (p.obs.fill_ts_ms, p.obs.seq, p.obs.trade_id),
            reverse=True,
        )[: cfg.window_size]

        pending_cnt = len(st.pending)
        settled_cnt = len(eval_probes)

        # Telemetry health determination (missing/overdue telemetry never masquerades as healthy)
        if st.invalid_telemetry:
            t_status = ToxicityTelemetryStatus.STALE_INVALID
        elif overdue >= cfg.stale_overdue_limit:
            t_status = ToxicityTelemetryStatus.STALE_INVALID
        elif overdue > 0:
            t_status = ToxicityTelemetryStatus.DEGRADED_OVERDUE
        elif settled_cnt == 0 and pending_cnt > 0:
            t_status = ToxicityTelemetryStatus.PARTIAL
        elif settled_cnt < cfg.min_samples:
            t_status = ToxicityTelemetryStatus.INSUFFICIENT
        else:
            t_status = ToxicityTelemetryStatus.HEALTHY

        if settled_cnt == 0:
            ev = ToxicityEvidence(
                settled_count=0,
                pending_count=pending_cnt,
                overdue_unsettled_count=overdue,
                expired_orphan_count=st.expired_orphans,
                duplicate_fills_ignored=st.duplicate_count,
                toxic_fill_rate=0.0,
                mean_markout_100_bps=None,
                mean_markout_500_bps=None,
                mean_markout_1000_bps=None,
                mean_excess_500_bps=None,
                mean_excess_z_500=None,
                vol_normalized_ratio=round(st.ewma_base_vol_ratio, 4),
                imbalance_alignment_score=round(abs(st.latest_imb), 4),
                fill_cluster_score=0.0,
                predator_evidence_score=0.0,
                post_fill_continuation_score=0.0,
                liquidity_deterioration_score=round(st.latest_liq_det, 4),
                adverse_selection_count=0,
                volatility_loss_count=0,
                macro_mtm_count=0,
                noise_count=0,
            )
            action = (
                RecommendedToxicityAction.PAUSE_OR_UNWIND
                if t_status == ToxicityTelemetryStatus.STALE_INVALID
                else RecommendedToxicityAction.MONITOR_CAUTION
            )
            spread_m = 2.60 if action == RecommendedToxicityAction.PAUSE_OR_UNWIND else 1.15
            size_m = 0.0 if action == RecommendedToxicityAction.PAUSE_OR_UNWIND else 0.80
            return SymbolToxicityAnalysis(
                symbol=symbol,
                now_ms=now_ms,
                toxicity_score=1.0 if t_status == ToxicityTelemetryStatus.STALE_INVALID else 0.0,
                confidence=0.0,
                classification=LossClassification.INSUFFICIENT_EVIDENCE,
                telemetry_status=t_status,
                recommended_action=action,
                suggested_spread_mult=spread_m,
                suggested_bid_size_mult=size_m,
                suggested_ask_size_mult=size_m,
                evidence=ev,
                explanation=f"{symbol}: {t_status.value} telemetry ({settled_cnt} settled, {overdue} overdue) -> {action.value}.",
            )

        m100s = [p.markout_100_bps for p in eval_probes if p.markout_100_bps is not None]
        m500s = [p.markout_500_bps for p in eval_probes if p.markout_500_bps is not None]
        m1000s = [p.markout_1000_bps for p in eval_probes if p.markout_1000_bps is not None]
        ex500s = [p.excess_500_bps for p in eval_probes if p.excess_500_bps is not None]
        z500s = [p.excess_z_500 for p in eval_probes if p.excess_z_500 is not None]

        adv_cnt = sum(1 for p in eval_probes if p.fill_class == LossClassification.GENUINE_ADVERSE_SELECTION)
        vol_cnt = sum(1 for p in eval_probes if p.fill_class == LossClassification.VOLATILITY_DRIVEN_LOSS)
        mtm_cnt = sum(1 for p in eval_probes if p.fill_class == LossClassification.NORMAL_INVENTORY_MTM)
        noise_cnt = sum(1 for p in eval_probes if p.fill_class == LossClassification.RANDOM_NOISE)

        tox_rate = adv_cnt / settled_cnt
        mean_score = sum(p.fill_adverse_score for p in eval_probes) / settled_cnt
        mean_imb_align = sum(p.imb_against_score for p in eval_probes) / settled_cnt
        mean_cluster = sum(p.cluster_score for p in eval_probes) / settled_cnt
        mean_pred = sum(p.predator_pre_score for p in eval_probes) / settled_cnt
        mean_cont = sum(p.continuation_score for p in eval_probes) / settled_cnt
        mean_liq = max(st.latest_liq_det, sum(p.liq_det_score for p in eval_probes) / settled_cnt)
        mean_vr = sum(p.vol_ratio_eff for p in eval_probes) / settled_cnt

        composite_tox = _clamp01(0.55 * tox_rate + 0.30 * mean_score + 0.15 * max(mean_pred, mean_cluster, mean_imb_align))

        # Classification of dominant regime among settled fills
        if t_status == ToxicityTelemetryStatus.STALE_INVALID:
            dom_class = LossClassification.INSUFFICIENT_EVIDENCE
        elif settled_cnt < cfg.min_samples and adv_cnt < max(3, cfg.min_samples // 2):
            dom_class = LossClassification.INSUFFICIENT_EVIDENCE
        elif adv_cnt >= max(2, int(math.ceil(0.30 * settled_cnt))) or composite_tox >= cfg.warn_toxicity_score:
            dom_class = LossClassification.GENUINE_ADVERSE_SELECTION
        elif mtm_cnt > max(adv_cnt, vol_cnt, noise_cnt):
            dom_class = LossClassification.NORMAL_INVENTORY_MTM
        elif vol_cnt > max(adv_cnt, noise_cnt):
            dom_class = LossClassification.VOLATILITY_DRIVEN_LOSS
        else:
            dom_class = LossClassification.RANDOM_NOISE

        sample_conf = _clamp01(settled_cnt / max(1, cfg.min_samples))
        if t_status in (ToxicityTelemetryStatus.STALE_INVALID, ToxicityTelemetryStatus.DEGRADED_OVERDUE):
            sample_conf *= 0.45

        # Defensive action recommendation + side-specific size throttling
        if t_status == ToxicityTelemetryStatus.STALE_INVALID:
            action = RecommendedToxicityAction.PAUSE_OR_UNWIND
            spread_mult = 2.60
            bid_mult = 0.0
            ask_mult = 0.0
        elif dom_class == LossClassification.GENUINE_ADVERSE_SELECTION:
            if composite_tox >= cfg.crit_toxicity_score:
                action = RecommendedToxicityAction.PAUSE_OR_UNWIND if tox_rate >= 0.75 else RecommendedToxicityAction.SELECTIVE_THROTTLE
                spread_mult = round(min(3.5, 1.8 + 1.8 * composite_tox), 4)
            else:
                action = RecommendedToxicityAction.WIDEN_QUOTES
                spread_mult = round(1.3 + 1.1 * composite_tox, 4)

            buy_adv = sum(1 for p in eval_probes if p.is_adverse and p.obs.side == Side.BUY)
            sell_adv = sum(1 for p in eval_probes if p.is_adverse and p.obs.side == Side.SELL)
            base_sz = max(0.20, 1.0 - 0.70 * composite_tox)
            bid_mult = round(base_sz * (0.45 if buy_adv > sell_adv else 1.0), 4)
            ask_mult = round(base_sz * (0.45 if sell_adv > buy_adv else 1.0), 4)
        elif t_status in (ToxicityTelemetryStatus.INSUFFICIENT, ToxicityTelemetryStatus.DEGRADED_OVERDUE):
            action = RecommendedToxicityAction.MONITOR_CAUTION
            spread_mult = 1.15
            bid_mult = 0.80
            ask_mult = 0.80
        elif dom_class == LossClassification.VOLATILITY_DRIVEN_LOSS:
            # Volatility widening caution without flagging genuine toxic throttle
            action = RecommendedToxicityAction.MONITOR_CAUTION
            spread_mult = round(1.15 + 0.15 * min(3.0, max(0.0, mean_vr - 1.0)), 4)
            bid_mult = 0.75
            ask_mult = 0.75
        else:
            action = RecommendedToxicityAction.NONE
            spread_mult = 1.0
            bid_mult = 1.0
            ask_mult = 1.0

        ev = ToxicityEvidence(
            settled_count=settled_cnt,
            pending_count=pending_cnt,
            overdue_unsettled_count=overdue,
            expired_orphan_count=st.expired_orphans,
            duplicate_fills_ignored=st.duplicate_count,
            toxic_fill_rate=round(tox_rate, 4),
            mean_markout_100_bps=round(sum(m100s) / len(m100s), 4) if m100s else None,
            mean_markout_500_bps=round(sum(m500s) / len(m500s), 4) if m500s else None,
            mean_markout_1000_bps=round(sum(m1000s) / len(m1000s), 4) if m1000s else None,
            mean_excess_500_bps=round(sum(ex500s) / len(ex500s), 4) if ex500s else None,
            mean_excess_z_500=round(sum(z500s) / len(z500s), 4) if z500s else None,
            vol_normalized_ratio=round(mean_vr, 4),
            imbalance_alignment_score=round(mean_imb_align, 4),
            fill_cluster_score=round(mean_cluster, 4),
            predator_evidence_score=round(mean_pred, 4),
            post_fill_continuation_score=round(mean_cont, 4),
            liquidity_deterioration_score=round(mean_liq, 4),
            adverse_selection_count=adv_cnt,
            volatility_loss_count=vol_cnt,
            macro_mtm_count=mtm_cnt,
            noise_count=noise_cnt,
        )
        explanation = (
            f"{symbol}: {dom_class.value} (tox={composite_tox:.2f}, conf={sample_conf:.2f}, "
            f"rate={tox_rate:.0%}, ex500={ev.mean_excess_500_bps}, status={t_status.value}) -> {action.value}"
        )
        return SymbolToxicityAnalysis(
            symbol=symbol,
            now_ms=now_ms,
            toxicity_score=round(composite_tox, 4),
            confidence=round(sample_conf, 4),
            classification=dom_class,
            telemetry_status=t_status,
            recommended_action=action,
            suggested_spread_mult=spread_mult,
            suggested_bid_size_mult=bid_mult,
            suggested_ask_size_mult=ask_mult,
            evidence=ev,
            explanation=explanation,
        )

    def analyze_portfolio(self, *, now_ms: int) -> PortfolioToxicitySummary:
        all_syms = sorted(set(self._instruments.keys()) | set(self._symbols.keys()))
        by_sym: Dict[str, SymbolToxicityAnalysis] = {
            s: self.analyze_symbol(s, now_ms=now_ms) for s in all_syms
        }
        if not by_sym:
            return PortfolioToxicitySummary(
                now_ms=now_ms,
                max_toxicity_score=0.0,
                mean_toxicity_score=0.0,
                healthy_symbol_count=0,
                stale_symbols=(),
                degraded_symbols=(),
                adverse_symbols=(),
                by_symbol={},
                recommended_action=RecommendedToxicityAction.NONE,
                explanation="NO_SYMBOLS_REGISTERED",
            )

        stale = tuple(s for s, a in by_sym.items() if a.telemetry_status == ToxicityTelemetryStatus.STALE_INVALID)
        degraded = tuple(s for s, a in by_sym.items() if a.telemetry_status == ToxicityTelemetryStatus.DEGRADED_OVERDUE)
        adverse = tuple(s for s, a in by_sym.items() if a.classification == LossClassification.GENUINE_ADVERSE_SELECTION)
        healthy_cnt = sum(1 for a in by_sym.values() if a.telemetry_status == ToxicityTelemetryStatus.HEALTHY)

        non_stale_scores = [
            a.toxicity_score for a in by_sym.values() if a.telemetry_status != ToxicityTelemetryStatus.STALE_INVALID
        ]
        max_sc = max(non_stale_scores) if non_stale_scores else (1.0 if stale else 0.0)
        mean_sc = (sum(non_stale_scores) / len(non_stale_scores)) if non_stale_scores else max_sc

        if len(stale) >= max(2, (len(by_sym) + 1) // 2):
            port_act = RecommendedToxicityAction.PAUSE_OR_UNWIND
        elif adverse:
            port_act = max(
                (by_sym[s].recommended_action for s in adverse),
                key=lambda act: (
                    RecommendedToxicityAction.NONE,
                    RecommendedToxicityAction.MONITOR_CAUTION,
                    RecommendedToxicityAction.WIDEN_QUOTES,
                    RecommendedToxicityAction.SELECTIVE_THROTTLE,
                    RecommendedToxicityAction.PAUSE_OR_UNWIND,
                ).index(act),
            )
        elif degraded or stale:
            port_act = RecommendedToxicityAction.MONITOR_CAUTION
        else:
            port_act = RecommendedToxicityAction.NONE

        return PortfolioToxicitySummary(
            now_ms=now_ms,
            max_toxicity_score=round(max_sc, 4),
            mean_toxicity_score=round(mean_sc, 4),
            healthy_symbol_count=healthy_cnt,
            stale_symbols=stale,
            degraded_symbols=degraded,
            adverse_symbols=adverse,
            by_symbol=by_sym,
            recommended_action=port_act,
            explanation=f"Portfolio: adverse={len(adverse)}/{len(by_sym)}, stale={len(stale)}, max_tox={max_sc:.2f} -> {port_act.value}",
        )


def build_calibrated_toxicity_config() -> ToxicityAnalyzerConfig:
    """
    Phase 3G calibrated toxicity analyzer thresholds restoring predator-flow
    recall under elevated EWMA volatility while preserving calm specificity.
    """
    return ToxicityAnalyzerConfig(
        vol_z_adverse_threshold=0.85,
        vol_z_extreme_threshold=1.85,
        predator_age_warn_ms=65.0,
    )
