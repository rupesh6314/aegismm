from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Deque, Dict, List, Mapping, Optional, Sequence, Set, Tuple


class LatencyHealthState(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    HIGH_LATENCY = "HIGH_LATENCY"
    STALE_DATA = "STALE_DATA"
    CLOCK_UNCERTAIN = "CLOCK_UNCERTAIN"
    TRANSPORT_FAILURE = "TRANSPORT_FAILURE"


LATENCY_STATE_SEVERITY: Dict[LatencyHealthState, int] = {
    LatencyHealthState.HEALTHY: 0,
    LatencyHealthState.DEGRADED: 1,
    LatencyHealthState.HIGH_LATENCY: 2,
    LatencyHealthState.STALE_DATA: 3,
    LatencyHealthState.CLOCK_UNCERTAIN: 4,
    LatencyHealthState.TRANSPORT_FAILURE: 5,
}


class LatencyRecommendation(str, Enum):
    NORMAL_QUOTING = "NORMAL_QUOTING"
    REDUCE_QUOTE_SIZE = "REDUCE_QUOTE_SIZE"
    SHORTEN_QUOTE_VALIDITY = "SHORTEN_QUOTE_VALIDITY"
    WIDEN_QUOTES = "WIDEN_QUOTES"
    WITHDRAW_QUOTES = "WITHDRAW_QUOTES"
    RISK_REDUCTION_ONLY = "RISK_REDUCTION_ONLY"
    EMERGENCY_HALT = "EMERGENCY_HALT"


REC_SEVERITY: Dict[LatencyRecommendation, int] = {
    LatencyRecommendation.NORMAL_QUOTING: 0,
    LatencyRecommendation.REDUCE_QUOTE_SIZE: 1,
    LatencyRecommendation.SHORTEN_QUOTE_VALIDITY: 2,
    LatencyRecommendation.WIDEN_QUOTES: 3,
    LatencyRecommendation.WITHDRAW_QUOTES: 4,
    LatencyRecommendation.RISK_REDUCTION_ONLY: 5,
    LatencyRecommendation.EMERGENCY_HALT: 6,
}


class OrderLifecycleState(str, Enum):
    SUBMITTED_PENDING_ACK = "SUBMITTED_PENDING_ACK"
    ACKED_OPEN = "ACKED_OPEN"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    REPLACE_PENDING = "REPLACE_PENDING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_CONFIRMED = "CANCEL_CONFIRMED"
    REJECTED = "REJECTED"
    TIMED_OUT_UNCERTAIN = "TIMED_OUT_UNCERTAIN"


TERMINAL_ORDER_STATES: Tuple[OrderLifecycleState, ...] = (
    OrderLifecycleState.FILLED,
    OrderLifecycleState.CANCEL_CONFIRMED,
    OrderLifecycleState.REJECTED,
)


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return min(hi, max(lo, val))


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * _clamp(q, 0.0, 1.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return ordered[lo]
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


@dataclass(frozen=True)
class LatencyThresholds:
    """Configurable rolling thresholds, timeouts, and hysteresis for Phase 3F."""

    rolling_window: int = 20
    max_order_history: int = 200
    max_dedup_ids: int = 2000

    # Market-data & end-to-end thresholds (aligned with aegis.env maxQuoteAge=500ms, maxSkew=250ms)
    md_age_warn_ms: float = 140.0
    md_age_high_ms: float = 300.0
    max_quote_age_ms: float = 500.0
    max_clock_skew_ms: float = 250.0
    feed_silence_stale_ms: float = 1500.0

    # Distinct transport & venue thresholds (never conflated with local CPU time)
    ingest_warn_ms: float = 80.0
    compute_warn_ms: float = 25.0
    submit_warn_ms: float = 50.0
    ack_warn_ms: float = 120.0
    ack_high_ms: float = 260.0
    ack_withdraw_ms: float = 450.0
    fill_notify_warn_ms: float = 150.0
    e2e_warn_ms: float = 160.0
    e2e_high_ms: float = 320.0
    e2e_withdraw_ms: float = 850.0
    ack_timeout_ms: float = 1000.0
    cancel_timeout_ms: float = 1000.0

    # Multi-observation / failure counts
    single_blip_guard_count: int = 2
    skew_regression_crit: int = 2
    missing_ack_crit: int = 2

    # Recovery hysteresis & minimum dwell
    hysteresis_exit_factor: float = 0.80
    stabilize_confirm_ticks: int = 3
    failure_recovery_confirm_ticks: int = 5
    min_dwell_degraded: int = 2
    min_dwell_high_latency: int = 3
    min_dwell_stale: int = 3
    min_dwell_clock_uncertain: int = 4
    min_dwell_transport_failure: int = 5

    def min_dwell_for(self, state: LatencyHealthState) -> int:
        return {
            LatencyHealthState.HEALTHY: 1,
            LatencyHealthState.DEGRADED: self.min_dwell_degraded,
            LatencyHealthState.HIGH_LATENCY: self.min_dwell_high_latency,
            LatencyHealthState.STALE_DATA: self.min_dwell_stale,
            LatencyHealthState.CLOCK_UNCERTAIN: self.min_dwell_clock_uncertain,
            LatencyHealthState.TRANSPORT_FAILURE: self.min_dwell_transport_failure,
        }[state]


@dataclass(frozen=True)
class LatencySample:
    """
    Raw millisecond timestamps & explicit durations for one tick/execution cycle.
    Missing optional timestamps remain None rather than defaulting to zero.
    """

    seq: int
    now_ms: int
    symbol: str = "PORTFOLIO"
    md_source_ts_ms: Optional[float] = None
    md_ingested_ts_ms: Optional[float] = None
    decision_start_ms: Optional[float] = None
    decision_done_ms: Optional[float] = None
    submit_sent_ms: Optional[float] = None
    ack_received_ms: Optional[float] = None
    fill_event_ts_ms: Optional[float] = None
    fill_received_ms: Optional[float] = None
    transport_error: bool = False


@dataclass(frozen=True)
class LatencyMetricsSnapshot:
    sample_count: int
    md_event_age_ms: Optional[float]
    md_ingestion_delay_ms: Optional[float]
    decision_compute_ms: Optional[float]
    quote_submit_ms: Optional[float]
    exchange_ack_ms: Optional[float]
    fill_notify_ms: Optional[float]
    end_to_end_ms: Optional[float]
    clock_skew_ms: Optional[float]
    p50_e2e_ms: float
    p95_e2e_ms: float
    p99_e2e_ms: float
    p95_ack_ms: float
    p95_md_age_ms: float
    p95_compute_ms: float
    timestamp_regressions: int
    uncertain_order_count: int
    missing_ack_timeouts: int
    duplicate_submissions_blocked: int
    duplicate_events_ignored: int
    out_of_order_events: int


@dataclass(frozen=True)
class LatencyDecision:
    seq: int
    now_ms: int
    health_state: LatencyHealthState
    previous_state: LatencyHealthState
    raw_target_state: LatencyHealthState
    recommendation: LatencyRecommendation
    quote_safe: bool
    allow_new_quotes: bool
    allow_risk_reducing: bool
    suggested_quote_ttl_ms: float
    suggested_spread_mult: float
    suggested_size_mult: float
    ticks_in_state: int
    stabilize_streak: int
    metrics: LatencyMetricsSnapshot
    reason_codes: Tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class TrackedOrderState:
    order_id: str
    symbol: str
    side: str
    quantity: int
    state: OrderLifecycleState
    submitted_ms: int
    last_event_seq: int
    last_update_ms: int
    filled_qty: int = 0
    is_confirmed_execution: bool = False
    is_cancel_confirmed: bool = False
    is_uncertain: bool = True
    pending_replace_id: Optional[str] = None
    duplicate_events: int = 0
    out_of_order_events: int = 0


@dataclass(frozen=True)
class OrderActionOutcome:
    accepted: bool
    order_id: str
    state: Optional[OrderLifecycleState]
    reason_code: str
    is_confirmed_execution: bool
    is_cancel_confirmed: bool
    is_uncertain: bool


class LatencyExecutionMonitor:
    """
    Isolated Phase 3F latency-awareness and order-safety state monitor.

    Explicitly separates local decision compute latency from network/exchange transport latency,
    computes rolling percentiles with hysteresis recovery, rejects stale quotes fail-closed,
    and tracks exact causal order uncertainty (cancel-requested vs cancel-confirmed,
    delayed/missing/out-of-order/duplicate acks and fills).
    """

    def __init__(self, thresholds: Optional[LatencyThresholds] = None) -> None:
        self.thresholds = thresholds or LatencyThresholds()
        w = max(5, self.thresholds.rolling_window)
        self._md_age_hist: Deque[float] = deque(maxlen=w)
        self._ingest_hist: Deque[float] = deque(maxlen=w)
        self._compute_hist: Deque[float] = deque(maxlen=w)
        self._submit_hist: Deque[float] = deque(maxlen=w)
        self._ack_hist: Deque[float] = deque(maxlen=w)
        self._fill_notify_hist: Deque[float] = deque(maxlen=w)
        self._e2e_hist: Deque[float] = deque(maxlen=w)
        self._skew_hist: Deque[float] = deque(maxlen=w)

        self._last_source_ts_by_sym: Dict[str, float] = {}
        self._last_fresh_md_now_ms: Optional[int] = None
        self._timestamp_regressions: int = 0
        self._consecutive_degraded: int = 0
        self._consecutive_high: int = 0
        self._sample_count: int = 0

        self._state: LatencyHealthState = LatencyHealthState.HEALTHY
        self._recommendation: LatencyRecommendation = LatencyRecommendation.NORMAL_QUOTING
        self._ticks_in_state: int = 0
        self._stabilize_streak: int = 0

        # Order safety & uncertainty tracking (bounded memory)
        self._orders: Dict[str, TrackedOrderState] = {}
        self._order_lru: Deque[str] = deque(maxlen=max(20, self.thresholds.max_order_history))
        self._seen_submit_ids: Set[str] = set()
        self._seen_submit_order: Deque[str] = deque(maxlen=max(100, self.thresholds.max_dedup_ids))
        self._duplicate_submissions_blocked: int = 0
        self._duplicate_events_ignored: int = 0
        self._out_of_order_events: int = 0
        self._missing_ack_timeouts: int = 0
        self._consecutive_ack_timeouts: int = 0

    def reset(self) -> None:
        self._md_age_hist.clear()
        self._ingest_hist.clear()
        self._compute_hist.clear()
        self._submit_hist.clear()
        self._ack_hist.clear()
        self._fill_notify_hist.clear()
        self._e2e_hist.clear()
        self._skew_hist.clear()
        self._last_source_ts_by_sym.clear()
        self._last_fresh_md_now_ms = None
        self._timestamp_regressions = 0
        self._consecutive_degraded = 0
        self._consecutive_high = 0
        self._sample_count = 0
        self._state = LatencyHealthState.HEALTHY
        self._recommendation = LatencyRecommendation.NORMAL_QUOTING
        self._ticks_in_state = 0
        self._stabilize_streak = 0
        self._orders.clear()
        self._order_lru.clear()
        self._seen_submit_ids.clear()
        self._seen_submit_order.clear()
        self._duplicate_submissions_blocked = 0
        self._duplicate_events_ignored = 0
        self._out_of_order_events = 0
        self._missing_ack_timeouts = 0
        self._consecutive_ack_timeouts = 0

    # -------------------------------------------------------------------------
    # Order & Quote Execution Safety API
    # -------------------------------------------------------------------------

    def submit_order(
        self,
        *,
        order_id: str,
        symbol: str,
        side: str,
        quantity: int,
        now_ms: int,
        quote_source_ts_ms: Optional[float] = None,
        event_seq: int = 1,
    ) -> OrderActionOutcome:
        if not order_id or order_id in self._seen_submit_ids:
            self._duplicate_submissions_blocked += 1
            existing = self._orders.get(order_id)
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=existing.state if existing else None,
                reason_code="DUPLICATE_SUBMISSION_BLOCKED",
                is_confirmed_execution=existing.is_confirmed_execution if existing else False,
                is_cancel_confirmed=existing.is_cancel_confirmed if existing else False,
                is_uncertain=existing.is_uncertain if existing else True,
            )

        if quantity <= 0 or side not in ("BUY", "SELL"):
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=None,
                reason_code="INVALID_ORDER_PARAMS",
                is_confirmed_execution=False,
                is_cancel_confirmed=False,
                is_uncertain=True,
            )

        # Reject stale or future-skewed quote submissions immediately
        if quote_source_ts_ms is not None:
            if not math.isfinite(quote_source_ts_ms):
                return OrderActionOutcome(
                    accepted=False,
                    order_id=order_id,
                    state=None,
                    reason_code="NON_FINITE_QUOTE_TIMESTAMP",
                    is_confirmed_execution=False,
                    is_cancel_confirmed=False,
                    is_uncertain=True,
                )
            skew = quote_source_ts_ms - float(now_ms)
            age = float(now_ms) - quote_source_ts_ms
            if skew > self.thresholds.max_clock_skew_ms:
                return OrderActionOutcome(
                    accepted=False,
                    order_id=order_id,
                    state=None,
                    reason_code="CLOCK_SKEW_REJECTED",
                    is_confirmed_execution=False,
                    is_cancel_confirmed=False,
                    is_uncertain=True,
                )
            if age > self.thresholds.max_quote_age_ms:
                return OrderActionOutcome(
                    accepted=False,
                    order_id=order_id,
                    state=None,
                    reason_code="STALE_QUOTE_REJECTED",
                    is_confirmed_execution=False,
                    is_cancel_confirmed=False,
                    is_uncertain=True,
                )

        if self._state in (
            LatencyHealthState.STALE_DATA,
            LatencyHealthState.CLOCK_UNCERTAIN,
            LatencyHealthState.TRANSPORT_FAILURE,
        ):
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=None,
                reason_code=f"BLOCKED_BY_LATENCY_STATE_{self._state.value}",
                is_confirmed_execution=False,
                is_cancel_confirmed=False,
                is_uncertain=True,
            )

        if len(self._seen_submit_order) == self._seen_submit_order.maxlen and self._seen_submit_order:
            self._seen_submit_ids.discard(self._seen_submit_order[0])
        self._seen_submit_order.append(order_id)
        self._seen_submit_ids.add(order_id)

        if len(self._order_lru) == self._order_lru.maxlen and self._order_lru:
            evicted = self._order_lru[0]
            if evicted != order_id:
                self._orders.pop(evicted, None)
        self._order_lru.append(order_id)

        tracked = TrackedOrderState(
            order_id=order_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            state=OrderLifecycleState.SUBMITTED_PENDING_ACK,
            submitted_ms=now_ms,
            last_event_seq=event_seq,
            last_update_ms=now_ms,
            filled_qty=0,
            is_confirmed_execution=False,
            is_cancel_confirmed=False,
            is_uncertain=True,
        )
        self._orders[order_id] = tracked
        return OrderActionOutcome(
            accepted=True,
            order_id=order_id,
            state=tracked.state,
            reason_code="SUBMITTED_PENDING_ACK",
            is_confirmed_execution=False,
            is_cancel_confirmed=False,
            is_uncertain=True,
        )

    def request_cancel(self, *, order_id: str, now_ms: int, event_seq: int) -> OrderActionOutcome:
        ord_st = self._orders.get(order_id)
        if ord_st is None:
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=None,
                reason_code="UNKNOWN_ORDER",
                is_confirmed_execution=False,
                is_cancel_confirmed=False,
                is_uncertain=True,
            )
        if ord_st.state in TERMINAL_ORDER_STATES:
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state,
                reason_code=f"ALREADY_TERMINAL_{ord_st.state.value}",
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=ord_st.is_cancel_confirmed,
                is_uncertain=ord_st.is_uncertain,
            )
        if event_seq <= ord_st.last_event_seq:
            self._duplicate_events_ignored += 1
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state,
                reason_code="STALE_OR_DUPLICATE_SEQ",
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=ord_st.is_cancel_confirmed,
                is_uncertain=ord_st.is_uncertain,
            )

        # Explicitly distinguish CANCEL_REQUESTED from CANCEL_CONFIRMED
        updated = TrackedOrderState(
            order_id=ord_st.order_id,
            symbol=ord_st.symbol,
            side=ord_st.side,
            quantity=ord_st.quantity,
            state=OrderLifecycleState.CANCEL_REQUESTED,
            submitted_ms=ord_st.submitted_ms,
            last_event_seq=event_seq,
            last_update_ms=now_ms,
            filled_qty=ord_st.filled_qty,
            is_confirmed_execution=ord_st.is_confirmed_execution,
            is_cancel_confirmed=False,
            is_uncertain=True,
            pending_replace_id=ord_st.pending_replace_id,
            duplicate_events=ord_st.duplicate_events,
            out_of_order_events=ord_st.out_of_order_events,
        )
        self._orders[order_id] = updated
        return OrderActionOutcome(
            accepted=True,
            order_id=order_id,
            state=updated.state,
            reason_code="CANCEL_REQUESTED_UNCONFIRMED",
            is_confirmed_execution=updated.is_confirmed_execution,
            is_cancel_confirmed=False,
            is_uncertain=True,
        )

    def request_cancel_replace(
        self,
        *,
        order_id: str,
        replace_id: str,
        now_ms: int,
        event_seq: int,
    ) -> OrderActionOutcome:
        ord_st = self._orders.get(order_id)
        if ord_st is None or ord_st.state in TERMINAL_ORDER_STATES:
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state if ord_st else None,
                reason_code="CANNOT_REPLACE_UNKNOWN_OR_TERMINAL",
                is_confirmed_execution=ord_st.is_confirmed_execution if ord_st else False,
                is_cancel_confirmed=ord_st.is_cancel_confirmed if ord_st else False,
                is_uncertain=ord_st.is_uncertain if ord_st else True,
            )
        if ord_st.state == OrderLifecycleState.REPLACE_PENDING or replace_id in self._seen_submit_ids:
            self._duplicate_submissions_blocked += 1
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state,
                reason_code="DUPLICATE_OR_CONCURRENT_REPLACE_BLOCKED",
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=True,
            )
        if event_seq <= ord_st.last_event_seq:
            self._duplicate_events_ignored += 1
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state,
                reason_code="STALE_SEQ_REPLACE_IGNORED",
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=True,
            )

        if len(self._seen_submit_order) == self._seen_submit_order.maxlen and self._seen_submit_order:
            self._seen_submit_ids.discard(self._seen_submit_order[0])
        self._seen_submit_order.append(replace_id)
        self._seen_submit_ids.add(replace_id)

        updated = TrackedOrderState(
            order_id=ord_st.order_id,
            symbol=ord_st.symbol,
            side=ord_st.side,
            quantity=ord_st.quantity,
            state=OrderLifecycleState.REPLACE_PENDING,
            submitted_ms=ord_st.submitted_ms,
            last_event_seq=event_seq,
            last_update_ms=now_ms,
            filled_qty=ord_st.filled_qty,
            is_confirmed_execution=ord_st.is_confirmed_execution,
            is_cancel_confirmed=False,
            is_uncertain=True,
            pending_replace_id=replace_id,
            duplicate_events=ord_st.duplicate_events,
            out_of_order_events=ord_st.out_of_order_events,
        )
        self._orders[order_id] = updated
        return OrderActionOutcome(
            accepted=True,
            order_id=order_id,
            state=updated.state,
            reason_code="REPLACE_PENDING_UNCERTAIN",
            is_confirmed_execution=updated.is_confirmed_execution,
            is_cancel_confirmed=False,
            is_uncertain=True,
        )

    def handle_venue_event(
        self,
        *,
        order_id: str,
        event_type: str,
        now_ms: int,
        event_seq: int,
        filled_delta: int = 0,
    ) -> OrderActionOutcome:
        """
        Process venue ACK, CANCEL_CONFIRM, FILL, REJECT cleanly across races & duplicates.
        Supports: ACK, CANCEL_CONFIRM, CANCEL_REJECT, FILL, REJECT.
        """
        ord_st = self._orders.get(order_id)
        if ord_st is None:
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=None,
                reason_code="UNKNOWN_ORDER_EVENT",
                is_confirmed_execution=False,
                is_cancel_confirmed=False,
                is_uncertain=True,
            )

        # Duplicate sequence guard
        if event_seq <= ord_st.last_event_seq:
            self._duplicate_events_ignored += 1
            self._orders[order_id] = TrackedOrderState(
                **{**ord_st.__dict__, "duplicate_events": ord_st.duplicate_events + 1}
            )
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state,
                reason_code="DUPLICATE_OR_STALE_EVENT_IGNORED",
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=ord_st.is_cancel_confirmed,
                is_uncertain=ord_st.is_uncertain,
            )

        # Terminal order cannot un-fill or un-cancel on late/out-of-order ACK/CANCEL_CONFIRM
        if ord_st.state in TERMINAL_ORDER_STATES:
            self._out_of_order_events += 1
            self._orders[order_id] = TrackedOrderState(
                **{**ord_st.__dict__, "out_of_order_events": ord_st.out_of_order_events + 1}
            )
            return OrderActionOutcome(
                accepted=False,
                order_id=order_id,
                state=ord_st.state,
                reason_code=f"LATE_EVENT_AFTER_TERMINAL_{ord_st.state.value}",
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=ord_st.is_cancel_confirmed,
                is_uncertain=ord_st.is_uncertain,
            )

        if event_type == "ACK":
            if ord_st.state in (
                OrderLifecycleState.CANCEL_REQUESTED,
                OrderLifecycleState.REPLACE_PENDING,
                OrderLifecycleState.PARTIALLY_FILLED,
            ):
                # Delayed ACK arriving after cancel request or partial fill must NOT overwrite cancel/fill state!
                self._out_of_order_events += 1
                self._orders[order_id] = TrackedOrderState(
                    **{**ord_st.__dict__, "out_of_order_events": ord_st.out_of_order_events + 1}
                )
                return OrderActionOutcome(
                    accepted=False,
                    order_id=order_id,
                    state=ord_st.state,
                    reason_code="OUT_OF_ORDER_LATE_ACK_PRESERVED_STATE",
                    is_confirmed_execution=ord_st.is_confirmed_execution,
                    is_cancel_confirmed=ord_st.is_cancel_confirmed,
                    is_uncertain=ord_st.is_uncertain,
                )
            self._consecutive_ack_timeouts = 0
            nxt = TrackedOrderState(
                order_id=ord_st.order_id,
                symbol=ord_st.symbol,
                side=ord_st.side,
                quantity=ord_st.quantity,
                state=OrderLifecycleState.ACKED_OPEN,
                submitted_ms=ord_st.submitted_ms,
                last_event_seq=event_seq,
                last_update_ms=now_ms,
                filled_qty=ord_st.filled_qty,
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=False,
                pending_replace_id=None,
                duplicate_events=ord_st.duplicate_events,
                out_of_order_events=ord_st.out_of_order_events,
            )
            self._orders[order_id] = nxt
            return OrderActionOutcome(
                accepted=True,
                order_id=order_id,
                state=nxt.state,
                reason_code="ACK_CONFIRMED_OPEN",
                is_confirmed_execution=nxt.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=False,
            )

        if event_type == "CANCEL_CONFIRM":
            self._consecutive_ack_timeouts = 0
            nxt = TrackedOrderState(
                order_id=ord_st.order_id,
                symbol=ord_st.symbol,
                side=ord_st.side,
                quantity=ord_st.quantity,
                state=OrderLifecycleState.CANCEL_CONFIRMED,
                submitted_ms=ord_st.submitted_ms,
                last_event_seq=event_seq,
                last_update_ms=now_ms,
                filled_qty=ord_st.filled_qty,
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=True,
                is_uncertain=False,
                pending_replace_id=None,
                duplicate_events=ord_st.duplicate_events,
                out_of_order_events=ord_st.out_of_order_events,
            )
            self._orders[order_id] = nxt
            return OrderActionOutcome(
                accepted=True,
                order_id=order_id,
                state=nxt.state,
                reason_code="CANCEL_CONFIRMED",
                is_confirmed_execution=nxt.is_confirmed_execution,
                is_cancel_confirmed=True,
                is_uncertain=False,
            )

        if event_type == "CANCEL_REJECT":
            # Order remains live/open until filled or cancelled again
            nxt = TrackedOrderState(
                order_id=ord_st.order_id,
                symbol=ord_st.symbol,
                side=ord_st.side,
                quantity=ord_st.quantity,
                state=OrderLifecycleState.ACKED_OPEN if ord_st.filled_qty == 0 else OrderLifecycleState.PARTIALLY_FILLED,
                submitted_ms=ord_st.submitted_ms,
                last_event_seq=event_seq,
                last_update_ms=now_ms,
                filled_qty=ord_st.filled_qty,
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=False,
                pending_replace_id=None,
                duplicate_events=ord_st.duplicate_events,
                out_of_order_events=ord_st.out_of_order_events,
            )
            self._orders[order_id] = nxt
            return OrderActionOutcome(
                accepted=True,
                order_id=order_id,
                state=nxt.state,
                reason_code="CANCEL_REJECTED_STILL_LIVE",
                is_confirmed_execution=nxt.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=False,
            )

        if event_type == "FILL":
            if filled_delta <= 0:
                return OrderActionOutcome(
                    accepted=False,
                    order_id=order_id,
                    state=ord_st.state,
                    reason_code="INVALID_FILL_DELTA",
                    is_confirmed_execution=ord_st.is_confirmed_execution,
                    is_cancel_confirmed=ord_st.is_cancel_confirmed,
                    is_uncertain=ord_st.is_uncertain,
                )
            ooo = 1 if ord_st.state == OrderLifecycleState.SUBMITTED_PENDING_ACK else 0
            if ooo:
                self._out_of_order_events += 1
            new_filled = min(ord_st.quantity, ord_st.filled_qty + filled_delta)
            new_state = (
                OrderLifecycleState.FILLED
                if new_filled >= ord_st.quantity
                else OrderLifecycleState.PARTIALLY_FILLED
            )
            self._consecutive_ack_timeouts = 0
            nxt = TrackedOrderState(
                order_id=ord_st.order_id,
                symbol=ord_st.symbol,
                side=ord_st.side,
                quantity=ord_st.quantity,
                state=new_state,
                submitted_ms=ord_st.submitted_ms,
                last_event_seq=event_seq,
                last_update_ms=now_ms,
                filled_qty=new_filled,
                is_confirmed_execution=True,
                is_cancel_confirmed=False,
                is_uncertain=(new_state != OrderLifecycleState.FILLED),
                pending_replace_id=None,
                duplicate_events=ord_st.duplicate_events,
                out_of_order_events=ord_st.out_of_order_events + ooo,
            )
            self._orders[order_id] = nxt
            return OrderActionOutcome(
                accepted=True,
                order_id=order_id,
                state=nxt.state,
                reason_code="FILL_RACES_CANCEL_OR_ACK" if (ooo or ord_st.state in (OrderLifecycleState.CANCEL_REQUESTED, OrderLifecycleState.REPLACE_PENDING)) else "FILL_CONFIRMED",
                is_confirmed_execution=True,
                is_cancel_confirmed=False,
                is_uncertain=nxt.is_uncertain,
            )

        if event_type == "REJECT":
            nxt = TrackedOrderState(
                order_id=ord_st.order_id,
                symbol=ord_st.symbol,
                side=ord_st.side,
                quantity=ord_st.quantity,
                state=OrderLifecycleState.REJECTED,
                submitted_ms=ord_st.submitted_ms,
                last_event_seq=event_seq,
                last_update_ms=now_ms,
                filled_qty=ord_st.filled_qty,
                is_confirmed_execution=ord_st.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=False,
                pending_replace_id=None,
                duplicate_events=ord_st.duplicate_events,
                out_of_order_events=ord_st.out_of_order_events,
            )
            self._orders[order_id] = nxt
            return OrderActionOutcome(
                accepted=True,
                order_id=order_id,
                state=nxt.state,
                reason_code="VENUE_REJECTED",
                is_confirmed_execution=nxt.is_confirmed_execution,
                is_cancel_confirmed=False,
                is_uncertain=False,
            )

        return OrderActionOutcome(
            accepted=False,
            order_id=order_id,
            state=ord_st.state,
            reason_code="UNSUPPORTED_EVENT_TYPE",
            is_confirmed_execution=ord_st.is_confirmed_execution,
            is_cancel_confirmed=ord_st.is_cancel_confirmed,
            is_uncertain=ord_st.is_uncertain,
        )

    def sweep_order_timeouts(self, *, now_ms: int) -> List[str]:
        """Flag overdue SUBMITTED_PENDING_ACK / CANCEL_REQUESTED / REPLACE_PENDING orders as TIMED_OUT_UNCERTAIN."""
        timed_out: List[str] = []
        th = self.thresholds
        for oid, ord_st in list(self._orders.items()):
            elapsed = now_ms - ord_st.last_update_ms
            if ord_st.state == OrderLifecycleState.SUBMITTED_PENDING_ACK and elapsed >= th.ack_timeout_ms:
                self._orders[oid] = TrackedOrderState(
                    **{**ord_st.__dict__, "state": OrderLifecycleState.TIMED_OUT_UNCERTAIN, "is_uncertain": True}
                )
                self._missing_ack_timeouts += 1
                self._consecutive_ack_timeouts += 1
                timed_out.append(oid)
            elif ord_st.state in (OrderLifecycleState.CANCEL_REQUESTED, OrderLifecycleState.REPLACE_PENDING) and elapsed >= th.cancel_timeout_ms:
                self._orders[oid] = TrackedOrderState(
                    **{**ord_st.__dict__, "state": OrderLifecycleState.TIMED_OUT_UNCERTAIN, "is_uncertain": True, "is_cancel_confirmed": False}
                )
                self._missing_ack_timeouts += 1
                self._consecutive_ack_timeouts += 1
                timed_out.append(oid)
        return sorted(timed_out)

    def get_order_state(self, order_id: str) -> Optional[TrackedOrderState]:
        return self._orders.get(order_id)

    # -------------------------------------------------------------------------
    # Tick Latency Evaluation & State Machine
    # -------------------------------------------------------------------------

    def observe(self, sample: LatencySample) -> LatencyDecision:
        th = self.thresholds
        prev_state = self._state
        reasons: list[str] = []
        self._sample_count += 1

        # Sweep overdue order acknowledgements / cancels cleanly
        self.sweep_order_timeouts(now_ms=sample.now_ms)

        # Validate non-finite inputs
        opt_timestamps = (
            sample.md_source_ts_ms,
            sample.md_ingested_ts_ms,
            sample.decision_start_ms,
            sample.decision_done_ms,
            sample.submit_sent_ms,
            sample.ack_received_ms,
            sample.fill_event_ts_ms,
            sample.fill_received_ms,
        )
        non_finite = any(v is not None and not math.isfinite(v) for v in opt_timestamps)

        # Compute all 8 distinct latency components carefully
        md_age_ms: Optional[float] = None
        clock_skew_ms: Optional[float] = None
        if sample.md_source_ts_ms is not None and math.isfinite(sample.md_source_ts_ms):
            ref_local = (
                sample.md_ingested_ts_ms
                if (sample.md_ingested_ts_ms is not None and math.isfinite(sample.md_ingested_ts_ms))
                else float(sample.now_ms)
            )
            # Positive source - local_ingest indicates remote clock ahead of local wall clock (skew uncertainty);
            # normal transit delay (source <= local_ingest) is zero forward skew and measured separately in ingest_delay_ms.
            clock_skew_ms = max(0.0, sample.md_source_ts_ms - ref_local)
            self._skew_hist.append(clock_skew_ms)

            md_age_ms = float(sample.now_ms) - sample.md_source_ts_ms
            self._md_age_hist.append(max(0.0, md_age_ms))

            # Track non-monotonic remote timestamp regression per symbol
            prev_src = self._last_source_ts_by_sym.get(sample.symbol)
            if prev_src is not None and sample.md_source_ts_ms < prev_src - 1.0:
                self._timestamp_regressions += 1
            elif prev_src is None or sample.md_source_ts_ms >= prev_src:
                self._last_source_ts_by_sym[sample.symbol] = sample.md_source_ts_ms
                if md_age_ms <= th.max_quote_age_ms and clock_skew_ms <= th.max_clock_skew_ms:
                    self._last_fresh_md_now_ms = sample.now_ms

        ingest_delay_ms: Optional[float] = None
        if (
            sample.md_source_ts_ms is not None
            and sample.md_ingested_ts_ms is not None
            and math.isfinite(sample.md_source_ts_ms)
            and math.isfinite(sample.md_ingested_ts_ms)
        ):
            ingest_delay_ms = sample.md_ingested_ts_ms - sample.md_source_ts_ms
            if ingest_delay_ms >= -th.max_clock_skew_ms:
                self._ingest_hist.append(max(0.0, ingest_delay_ms))

        compute_ms: Optional[float] = None
        negative_local_duration = False
        if (
            sample.decision_start_ms is not None
            and sample.decision_done_ms is not None
            and math.isfinite(sample.decision_start_ms)
            and math.isfinite(sample.decision_done_ms)
        ):
            compute_ms = sample.decision_done_ms - sample.decision_start_ms
            if compute_ms < -1e-6:
                negative_local_duration = True
            else:
                self._compute_hist.append(max(0.0, compute_ms))

        submit_ms: Optional[float] = None
        if (
            sample.decision_done_ms is not None
            and sample.submit_sent_ms is not None
            and math.isfinite(sample.decision_done_ms)
            and math.isfinite(sample.submit_sent_ms)
        ):
            submit_ms = sample.submit_sent_ms - sample.decision_done_ms
            if submit_ms < -1e-6:
                negative_local_duration = True
            else:
                self._submit_hist.append(max(0.0, submit_ms))

        ack_ms: Optional[float] = None
        if (
            sample.submit_sent_ms is not None
            and sample.ack_received_ms is not None
            and math.isfinite(sample.submit_sent_ms)
            and math.isfinite(sample.ack_received_ms)
        ):
            ack_ms = sample.ack_received_ms - sample.submit_sent_ms
            if ack_ms < -1e-6:
                negative_local_duration = True
            else:
                self._ack_hist.append(max(0.0, ack_ms))

        fill_notify_ms: Optional[float] = None
        if (
            sample.fill_event_ts_ms is not None
            and sample.fill_received_ms is not None
            and math.isfinite(sample.fill_event_ts_ms)
            and math.isfinite(sample.fill_received_ms)
        ):
            fill_notify_ms = sample.fill_received_ms - sample.fill_event_ts_ms
            if fill_notify_ms >= -th.max_clock_skew_ms:
                self._fill_notify_hist.append(max(0.0, fill_notify_ms))

        # End-to-end observed latency (source/ingest -> ack or current decision) — NEVER shrinks on fast CPU!
        e2e_ms: Optional[float] = None
        if ack_ms is not None and md_age_ms is not None:
            e2e_ms = max(0.0, md_age_ms) + max(0.0, submit_ms or 0.0) + max(0.0, ack_ms)
        elif sample.md_source_ts_ms is not None and sample.ack_received_ms is not None and math.isfinite(sample.ack_received_ms) and math.isfinite(sample.md_source_ts_ms):
            e2e_ms = max(0.0, sample.ack_received_ms - sample.md_source_ts_ms)
        elif md_age_ms is not None:
            e2e_ms = max(0.0, md_age_ms) + max(0.0, compute_ms or 0.0) + max(0.0, submit_ms or 0.0)
        elif ack_ms is not None:
            e2e_ms = max(0.0, compute_ms or 0.0) + max(0.0, submit_ms or 0.0) + max(0.0, ack_ms)
        if e2e_ms is not None and math.isfinite(e2e_ms):
            self._e2e_hist.append(e2e_ms)

        p50_e2e = _percentile(list(self._e2e_hist), 0.50)
        p95_e2e = _percentile(list(self._e2e_hist), 0.95)
        p99_e2e = _percentile(list(self._e2e_hist), 0.99)
        p95_ack = _percentile(list(self._ack_hist), 0.95)
        p95_md_age = _percentile(list(self._md_age_hist), 0.95)
        p95_compute = _percentile(list(self._compute_hist), 0.95)

        uncertain_cnt = sum(1 for o in self._orders.values() if o.is_uncertain)
        silence_ms = (
            float(sample.now_ms - self._last_fresh_md_now_ms)
            if self._last_fresh_md_now_ms is not None
            else 0.0
        )

        # Rolling consecutive breach tracking (avoid firing non-critical HIGH/DEGRADED on a single blip)
        is_high_now = (
            (e2e_ms is not None and e2e_ms >= th.e2e_high_ms)
            or (ack_ms is not None and ack_ms >= th.ack_high_ms)
            or (md_age_ms is not None and md_age_ms >= th.md_age_high_ms)
        )
        is_deg_now = (
            (e2e_ms is not None and e2e_ms >= th.e2e_warn_ms)
            or (ack_ms is not None and ack_ms >= th.ack_warn_ms)
            or (ingest_delay_ms is not None and ingest_delay_ms >= th.ingest_warn_ms)
            or (md_age_ms is not None and md_age_ms >= th.md_age_warn_ms)
            or (compute_ms is not None and compute_ms >= th.compute_warn_ms)
            or (fill_notify_ms is not None and fill_notify_ms >= th.fill_notify_warn_ms)
        )
        self._consecutive_high = self._consecutive_high + 1 if is_high_now else 0
        self._consecutive_degraded = self._consecutive_degraded + 1 if is_deg_now else 0

        # Classify target LatencyHealthState
        skew_breach = clock_skew_ms is not None and abs(clock_skew_ms) > th.max_clock_skew_ms
        stale_breach = (
            (md_age_ms is not None and md_age_ms >= th.max_quote_age_ms)
            or (self._last_fresh_md_now_ms is not None and silence_ms > th.feed_silence_stale_ms)
        )

        if (
            sample.transport_error
            or non_finite
            or self._consecutive_ack_timeouts >= th.missing_ack_crit
        ):
            raw_state = LatencyHealthState.TRANSPORT_FAILURE
            if sample.transport_error:
                reasons.append("TRANSPORT_ERROR_SIGNALLED")
            if non_finite:
                reasons.append("NON_FINITE_TIMESTAMP")
            if self._consecutive_ack_timeouts >= th.missing_ack_crit:
                reasons.append(f"MISSING_ACK_TIMEOUTS_{self._consecutive_ack_timeouts}")
        elif skew_breach or negative_local_duration or self._timestamp_regressions >= th.skew_regression_crit:
            raw_state = LatencyHealthState.CLOCK_UNCERTAIN
            if skew_breach and clock_skew_ms is not None:
                reasons.append(f"CLOCK_SKEW_{clock_skew_ms:+.0f}MS")
            if negative_local_duration:
                reasons.append("NEGATIVE_LOCAL_DURATION")
            if self._timestamp_regressions >= th.skew_regression_crit:
                reasons.append(f"TIMESTAMP_REGRESSIONS_{self._timestamp_regressions}")
        elif stale_breach:
            raw_state = LatencyHealthState.STALE_DATA
            reasons.append(f"STALE_MD_AGE_{(md_age_ms if md_age_ms is not None else silence_ms):.0f}MS")
        elif (
            (p95_e2e >= th.e2e_high_ms or p95_ack >= th.ack_high_ms or p95_md_age >= th.md_age_high_ms)
            and self._consecutive_high >= th.single_blip_guard_count
        ):
            raw_state = LatencyHealthState.HIGH_LATENCY
            reasons.append(f"HIGH_P95_LATENCY_E2E={p95_e2e:.0f}MS_ACK={p95_ack:.0f}MS")
        elif (
            (p95_e2e >= th.e2e_warn_ms or p95_ack >= th.ack_warn_ms or p95_md_age >= th.md_age_warn_ms or p95_compute >= th.compute_warn_ms)
            and self._consecutive_degraded >= th.single_blip_guard_count
        ):
            raw_state = LatencyHealthState.DEGRADED
            reasons.append(f"DEGRADED_P95_E2E={p95_e2e:.0f}MS")
        else:
            raw_state = LatencyHealthState.HEALTHY

        # Apply hysteresis & recovery dwell state machine
        new_state, ticks_in_state, stab_streak, hyst_note = self._apply_state_hysteresis(
            raw_state=raw_state,
            p95_e2e=p95_e2e,
            p95_ack=p95_ack,
            p95_md_age=p95_md_age,
            stale_breach=stale_breach,
            skew_breach=skew_breach,
            non_finite=non_finite,
            transport_error=sample.transport_error,
        )
        if hyst_note:
            reasons.append(hyst_note)

        # Map health state + telemetry into explicit defensive recommendation
        rec, allow_new, allow_red, ttl_ms, spread_mult, size_mult = self._recommend_action(
            state=new_state,
            p95_e2e=p95_e2e,
            p95_ack=p95_ack,
            p95_md_age=p95_md_age,
            p95_compute=p95_compute,
            uncertain_cnt=uncertain_cnt,
            prev_state=prev_state,
        )
        self._recommendation = rec

        snapshot = LatencyMetricsSnapshot(
            sample_count=self._sample_count,
            md_event_age_ms=round(md_age_ms, 3) if md_age_ms is not None else None,
            md_ingestion_delay_ms=round(ingest_delay_ms, 3) if ingest_delay_ms is not None else None,
            decision_compute_ms=round(compute_ms, 3) if compute_ms is not None else None,
            quote_submit_ms=round(submit_ms, 3) if submit_ms is not None else None,
            exchange_ack_ms=round(ack_ms, 3) if ack_ms is not None else None,
            fill_notify_ms=round(fill_notify_ms, 3) if fill_notify_ms is not None else None,
            end_to_end_ms=round(e2e_ms, 3) if e2e_ms is not None else None,
            clock_skew_ms=round(clock_skew_ms, 3) if clock_skew_ms is not None else None,
            p50_e2e_ms=round(p50_e2e, 3),
            p95_e2e_ms=round(p95_e2e, 3),
            p99_e2e_ms=round(p99_e2e, 3),
            p95_ack_ms=round(p95_ack, 3),
            p95_md_age_ms=round(p95_md_age, 3),
            p95_compute_ms=round(p95_compute, 3),
            timestamp_regressions=self._timestamp_regressions,
            uncertain_order_count=uncertain_cnt,
            missing_ack_timeouts=self._missing_ack_timeouts,
            duplicate_submissions_blocked=self._duplicate_submissions_blocked,
            duplicate_events_ignored=self._duplicate_events_ignored,
            out_of_order_events=self._out_of_order_events,
        )
        explanation = (
            f"Latency={new_state.value} -> {rec.value} (p95_e2e={p95_e2e:.1f}ms, "
            f"p95_ack={p95_ack:.1f}ms, p95_mdAge={p95_md_age:.1f}ms, ttl={ttl_ms:.0f}ms)"
        )
        return LatencyDecision(
            seq=sample.seq,
            now_ms=sample.now_ms,
            health_state=new_state,
            previous_state=prev_state,
            raw_target_state=raw_state,
            recommendation=rec,
            quote_safe=allow_new,
            allow_new_quotes=allow_new,
            allow_risk_reducing=allow_red,
            suggested_quote_ttl_ms=ttl_ms,
            suggested_spread_mult=spread_mult,
            suggested_size_mult=size_mult,
            ticks_in_state=ticks_in_state,
            stabilize_streak=stab_streak,
            metrics=snapshot,
            reason_codes=tuple(reasons) or ("LATENCY_HEALTHY",),
            explanation=explanation,
        )

    def _apply_state_hysteresis(
        self,
        *,
        raw_state: LatencyHealthState,
        p95_e2e: float,
        p95_ack: float,
        p95_md_age: float,
        stale_breach: bool,
        skew_breach: bool,
        non_finite: bool,
        transport_error: bool,
    ) -> Tuple[LatencyHealthState, int, int, str]:
        th = self.thresholds
        cur = self._state
        cur_sev = LATENCY_STATE_SEVERITY[cur]
        tgt_sev = LATENCY_STATE_SEVERITY[raw_state]

        if tgt_sev > cur_sev:
            self._state = raw_state
            self._ticks_in_state = 1
            self._stabilize_streak = 0
            return raw_state, 1, 0, f"ESCALATE_{cur.value}->{raw_state.value}"

        if tgt_sev == cur_sev:
            self._ticks_in_state += 1
            self._stabilize_streak = 0
            return cur, self._ticks_in_state, 0, ""

        # Downgrade check: require hysteresis exit margin & min dwell + stabilization streak
        self._ticks_in_state += 1
        hyst = th.hysteresis_exit_factor
        recovered_metrics = (
            not stale_breach
            and not skew_breach
            and not non_finite
            and not transport_error
            and p95_e2e <= th.e2e_warn_ms * hyst
            and p95_ack <= th.ack_warn_ms * hyst
            and p95_md_age <= th.md_age_warn_ms * hyst
        )
        if raw_state == LatencyHealthState.HEALTHY and not recovered_metrics and cur in (
            LatencyHealthState.DEGRADED,
            LatencyHealthState.HIGH_LATENCY,
        ):
            # Rolling window still above exit hysteresis band
            self._stabilize_streak = 0
            return cur, self._ticks_in_state, 0, f"HYSTERESIS_BAND_HOLD({cur.value})"

        self._stabilize_streak += 1
        dwell = th.min_dwell_for(cur)
        confirm = (
            th.failure_recovery_confirm_ticks
            if cur in (LatencyHealthState.TRANSPORT_FAILURE, LatencyHealthState.CLOCK_UNCERTAIN, LatencyHealthState.STALE_DATA)
            else th.stabilize_confirm_ticks
        )

        if self._ticks_in_state >= dwell and self._stabilize_streak >= confirm:
            # Step-down recovery from severe failure states
            if cur == LatencyHealthState.TRANSPORT_FAILURE and tgt_sev < LATENCY_STATE_SEVERITY[LatencyHealthState.HIGH_LATENCY]:
                nxt = LatencyHealthState.HIGH_LATENCY
            elif cur in (LatencyHealthState.STALE_DATA, LatencyHealthState.CLOCK_UNCERTAIN) and raw_state == LatencyHealthState.HEALTHY:
                nxt = LatencyHealthState.DEGRADED
            else:
                nxt = raw_state
            self._state = nxt
            self._ticks_in_state = 1
            self._stabilize_streak = 0
            if nxt == LatencyHealthState.HEALTHY:
                self._timestamp_regressions = 0
                self._consecutive_ack_timeouts = 0
            return nxt, 1, 0, f"STEP_DOWN_{cur.value}->{nxt.value}"

        return cur, self._ticks_in_state, self._stabilize_streak, f"RECOVERY_HOLD({self._ticks_in_state}/{dwell},stab={self._stabilize_streak}/{confirm})"

    def _recommend_action(
        self,
        *,
        state: LatencyHealthState,
        p95_e2e: float,
        p95_ack: float,
        p95_md_age: float,
        p95_compute: float,
        uncertain_cnt: int,
        prev_state: LatencyHealthState,
    ) -> Tuple[LatencyRecommendation, bool, bool, float, float, float]:
        th = self.thresholds
        if state == LatencyHealthState.TRANSPORT_FAILURE:
            return LatencyRecommendation.EMERGENCY_HALT, False, False, 0.0, 3.5, 0.0
        if state in (LatencyHealthState.STALE_DATA, LatencyHealthState.CLOCK_UNCERTAIN):
            return LatencyRecommendation.WITHDRAW_QUOTES, False, True, 0.0, 2.8, 0.0
        if state == LatencyHealthState.HIGH_LATENCY:
            if uncertain_cnt >= th.missing_ack_crit or prev_state == LatencyHealthState.TRANSPORT_FAILURE:
                return LatencyRecommendation.RISK_REDUCTION_ONLY, False, True, 120.0, 2.4, 0.0
            if p95_e2e >= th.e2e_withdraw_ms or p95_ack >= th.ack_withdraw_ms:
                return LatencyRecommendation.WITHDRAW_QUOTES, False, True, 0.0, 2.6, 0.0
            return LatencyRecommendation.WIDEN_QUOTES, True, True, 200.0, 1.65, 0.45
        if state == LatencyHealthState.DEGRADED:
            if p95_md_age >= th.md_age_warn_ms or p95_e2e >= th.e2e_warn_ms:
                ttl = max(180.0, th.max_quote_age_ms - max(p95_md_age, p95_ack))
                return LatencyRecommendation.SHORTEN_QUOTE_VALIDITY, True, True, round(ttl, 1), 1.25, 0.65
            # Pure local compute slowdown or mild ack variance -> REDUCE_QUOTE_SIZE
            _ = p95_compute
            return LatencyRecommendation.REDUCE_QUOTE_SIZE, True, True, 350.0, 1.15, 0.60
        return LatencyRecommendation.NORMAL_QUOTING, True, True, th.max_quote_age_ms, 1.0, 1.0
