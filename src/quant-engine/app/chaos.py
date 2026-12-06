from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, Optional, Tuple
import numpy as np

from .models import ChaosConfig


@dataclass
class DelayedTick:
    symbol: str
    fair_value: float
    vol_annual: float
    imbalance: float
    source_ts_ms: int
    deliver_at_ms: int


class ChaosPipeline:
    """
    Production degradation & backpressure simulator:
    - Time-ordered delay buffer (produces authentic quote age > 500ms under latency)
    - Probabilistic packet loss before the Market Maker perceives ticks
    """

    def __init__(self, seed: int = 7, buffer_maxlen: int = 500) -> None:
        self.rng = np.random.default_rng(seed)
        self.config = ChaosConfig()
        self.buffer_maxlen = buffer_maxlen
        self._buffers: Dict[str, Deque[DelayedTick]] = {}
        self._last_delivered: Dict[str, DelayedTick] = {}
        self.total_dropped_ticks: int = 0
        self._dropped_since_last_poll: int = 0

    def update_config(self, cfg: ChaosConfig) -> None:
        self.config = cfg

    def push_market_tick(
        self,
        symbol: str,
        fair_value: float,
        vol_annual: float,
        imbalance: float,
        now_ms: int,
    ) -> None:
        if symbol not in self._buffers:
            self._buffers[symbol] = deque(maxlen=self.buffer_maxlen)

        if self.config.packet_loss_pct > 0.0:
            if float(self.rng.random()) * 100.0 < self.config.packet_loss_pct:
                self.total_dropped_ticks += 1
                self._dropped_since_last_poll += 1
                return

        deliver_at = now_ms + int(self.config.latency_ms)
        self._buffers[symbol].append(
            DelayedTick(
                symbol=symbol,
                fair_value=fair_value,
                vol_annual=vol_annual,
                imbalance=imbalance,
                source_ts_ms=now_ms,
                deliver_at_ms=deliver_at,
            )
        )

    def pop_perceived_tick(self, symbol: str, now_ms: int) -> Tuple[Optional[DelayedTick], float]:
        buf = self._buffers.get(symbol)
        delivered: Optional[DelayedTick] = None

        if buf:
            while buf and buf[0].deliver_at_ms <= now_ms:
                delivered = buf.popleft()

        if delivered is not None:
            self._last_delivered[symbol] = delivered
        else:
            delivered = self._last_delivered.get(symbol)

        lag_ms = 0.0
        if delivered is not None:
            lag_ms = float(max(0, now_ms - delivered.source_ts_ms))
        return delivered, lag_ms

    def consume_dropped_delta(self) -> int:
        delta = self._dropped_since_last_poll
        self._dropped_since_last_poll = 0
        return delta

    def queue_depth(self) -> int:
        return sum(len(q) for q in self._buffers.values())
