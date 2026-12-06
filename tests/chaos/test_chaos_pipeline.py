from app.chaos import ChaosPipeline
from app.models import ChaosConfig


def test_chaos_2000ms_latency_delay_pipeline() -> None:
    chaos = ChaosPipeline(seed=1)
    chaos.update_config(ChaosConfig(latency_ms=2000, packet_loss_pct=0.0))

    chaos.push_market_tick("GOVT-10Y", 100.0, 0.04, 0.0, now_ms=1000)
    tick_early, _ = chaos.pop_perceived_tick("GOVT-10Y", now_ms=2500)
    assert tick_early is None

    tick_late, lag_ms = chaos.pop_perceived_tick("GOVT-10Y", now_ms=3050)
    assert tick_late is not None
    assert lag_ms == 2050.0
