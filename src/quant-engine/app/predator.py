from __future__ import annotations

import math
from typing import Optional
import numpy as np

from .models import CounterpartyType, FillProposal, InstrumentSpec, QuoteEvent, Side


class AdversarialPredator:
    """
    Adversarial order-flow agent that exploits stale or mispriced MM quotes.
    """

    def __init__(self, seed: int = 99) -> None:
        self.rng = np.random.default_rng(seed)
        self.total_snipes = 0
        self.cumulative_edge_bps = 0.0

    def evaluate_and_attack(
        self,
        spec: InstrumentSpec,
        quote: QuoteEvent,
        true_fair_value: float,
        momentum_bps: float,
        seq: int,
        now_ms: int,
        aggression: float = 1.0,
    ) -> Optional[FillProposal]:
        if quote.status == "HALTED" or aggression <= 0.0:
            return None

        ask_edge_bps = ((true_fair_value - quote.ask_price) / max(1e-6, quote.ask_price)) * 10000.0
        bid_edge_bps = ((quote.bid_price - true_fair_value) / max(1e-6, quote.bid_price)) * 10000.0
        min_edge_bps = max(0.35, 1.2 / max(0.3, aggression))

        chosen_side: Optional[Side] = None
        fill_price = 0.0
        avail_size = 0
        edge_bps = 0.0
        directional_align = 0.0

        if ask_edge_bps >= bid_edge_bps and ask_edge_bps > min_edge_bps and quote.ask_size > 0:
            chosen_side = Side.SELL
            fill_price = quote.ask_price
            avail_size = quote.ask_size
            edge_bps = ask_edge_bps
            directional_align = max(0.0, momentum_bps)
        elif bid_edge_bps > ask_edge_bps and bid_edge_bps > min_edge_bps and quote.bid_size > 0:
            chosen_side = Side.BUY
            fill_price = quote.bid_price
            avail_size = quote.bid_size
            edge_bps = bid_edge_bps
            directional_align = max(0.0, -momentum_bps)

        if chosen_side is None:
            return None

        staleness_factor = min(3.0, quote.quote_age_ms / 120.0)
        logit = (
            -1.2
            + 0.65 * edge_bps
            + 0.8 * staleness_factor
            + 0.15 * directional_align
            + 0.7 * (aggression - 1.0)
        )
        prob = 1.0 / (1.0 + math.exp(-max(-10.0, min(10.0, logit))))

        if float(self.rng.random()) > prob:
            return None

        qty = max(1, min(avail_size, spec.lot_size))
        self.total_snipes += 1
        self.cumulative_edge_bps += edge_bps

        mid = 0.5 * (quote.bid_price + quote.ask_price)
        fill_ytm = quote.ask_ytm_pct if chosen_side == Side.SELL else quote.bid_ytm_pct
        mid_ytm = 0.5 * (quote.bid_ytm_pct + quote.ask_ytm_pct)
        return FillProposal(
            quote_id=quote.quote_id,
            seq=seq,
            symbol=spec.symbol,
            side=chosen_side,
            fill_price=fill_price,
            quantity=qty,
            mid_price_at_fill=round(mid, 6),
            fair_value_at_fill=round(true_fair_value, 6),
            fill_ytm_pct=round(fill_ytm, 4),
            mid_ytm_pct=round(mid_ytm, 4),
            counterparty_type=CounterpartyType.PREDATOR,
            quote_age_ms=quote.quote_age_ms,
            quote_issued_ts_ms=quote.quote_issued_ts_ms if quote.quote_issued_ts_ms > 0 else quote.ts_ms,
            snipe_score=round(prob, 4),
            ts_ms=now_ms,
        )

    def maybe_generate_noise_fill(
        self,
        spec: InstrumentSpec,
        quote: QuoteEvent,
        true_fair_value: float,
        seq: int,
        now_ms: int,
        dt_sec: float,
    ) -> Optional[FillProposal]:
        if quote.status == "HALTED":
            return None

        mid = 0.5 * (quote.bid_price + quote.ask_price)
        half_spread_dollars = max(spec.tick_size, 0.5 * (quote.ask_price - quote.bid_price))
        arrival_rate = 1.6 * math.exp(-18.0 * half_spread_dollars)
        p_fill = min(0.35, arrival_rate * dt_sec)

        if float(self.rng.random()) > p_fill:
            return None

        if float(self.rng.random()) < 0.5 and quote.bid_size > 0:
            side = Side.BUY
            fill_price = quote.bid_price
            fill_ytm = quote.bid_ytm_pct
            qty = min(quote.bid_size, max(1, spec.lot_size // 2))
        elif quote.ask_size > 0:
            side = Side.SELL
            fill_price = quote.ask_price
            fill_ytm = quote.ask_ytm_pct
            qty = min(quote.ask_size, max(1, spec.lot_size // 2))
        else:
            return None

        mid_ytm = 0.5 * (quote.bid_ytm_pct + quote.ask_ytm_pct)
        return FillProposal(
            quote_id=quote.quote_id,
            seq=seq,
            symbol=spec.symbol,
            side=side,
            fill_price=fill_price,
            quantity=qty,
            mid_price_at_fill=round(mid, 6),
            fair_value_at_fill=round(true_fair_value, 6),
            fill_ytm_pct=round(fill_ytm, 4),
            mid_ytm_pct=round(mid_ytm, 4),
            counterparty_type=CounterpartyType.NOISE_FLOW,
            quote_age_ms=quote.quote_age_ms,
            quote_issued_ts_ms=quote.quote_issued_ts_ms if quote.quote_issued_ts_ms > 0 else quote.ts_ms,
            snipe_score=0.0,
            ts_ms=now_ms,
        )
