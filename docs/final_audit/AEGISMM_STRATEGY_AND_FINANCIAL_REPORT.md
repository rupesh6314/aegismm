# AegisMM — Strategy & Financial Integrity Audit Report

- **Audit Date:** 2026-12-06
- **Baseline Artifacts Verified:** [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json), [PHASE_2_BASELINE_STRATEGY_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_2_BASELINE_STRATEGY_REPORT.md), [PHASE_3_BASELINE_REPRODUCTION.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_3_BASELINE_REPRODUCTION.md), [bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md)

---

## 1. Live Production Strategy Financial Reality (Phase 2 / Phase 3A Baseline)

Because **Phases `3B–3F` are not wired into [engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py) or [strategy.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy.py)**, the live production strategy remains unmodified Phase 2 (`Avellaneda-Stoikov` with `gamma=0.30, kappa=25.0, horizon_years=5e-5`, `JumpVolatilityDetector`, and `ToxicityTracker`).

### 12-Regime Mean Metrics Across 20 Paired Seeds (`1..20`)

| Regime | Total PnL | Spread Capture | Drift / Inv PnL | Net @0.5bps | Net @1.0bps | Net @2.0bps | Max DD | Raw Tick Sharpe | Toxic Rate | +500ms Markout | Audit Judgment |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `calm` | +13.04 | +13.47 | -0.44 | +11.03 | +9.02 | +5.00 | 3.05 | +0.28 | 13.1% | +3.39 bps | Genuine spread profit |
| `normal_mean_reverting` | +12.64 | +12.35 | +0.29 | +10.53 | +8.41 | +4.19 | 2.57 | +0.30 | 20.0% | +3.09 bps | Genuine spread profit |
| `noise_flow_only` | +15.34 | +15.02 | +0.32 | +13.64 | +11.93 | +8.51 | 2.48 | +0.31 | 6.2% | +4.54 bps | Genuine spread profit |
| `predator_flow` | +10.14 | +9.59 | +0.55 | +8.24 | +6.35 | +2.55 | 1.94 | +0.25 | 26.8% | +2.37 bps | Profitable (high turnover drag @2bps) |
| `packet_loss` (`25%`) | +10.48 | +10.33 | +0.15 | +8.47 | +6.46 | +2.43 | 2.25 | +0.26 | 24.9% | +2.52 bps | Resilient spread capture |
| `high_latency` (`600ms`) | +0.36 | +0.61 | -0.26 | +0.21 | +0.07 | -0.23 | 2.23 | -0.00 | 15.4% | +1.56 bps | `99.4%` shut down (`0.58%` fill rate) |
| `combined_latency_adverse` | +2.96 | +2.30 | +0.67 | +1.23 | **-0.51** | **-3.98** | 3.11 | +0.06 | 40.8% | +0.47 bps | **Fails at `1.0 bps` fee** |
| `sudden_price_jumps` | **-0.19** | +8.06 | **-8.25** | -2.06 | -3.93 | -7.67 | **48.36** | -0.00 | 31.5% | +2.63 bps | **Severe drawdown ($48.36)** |
| `high_volatility` | **-3.67** | **-3.27** | -0.40 | -4.31 | -4.96 | -6.25 | 4.72 | -0.13 | **53.4%** | **-2.58 bps** | **Losing regime (adverse selection)** |
| `combined_vol_predator` | **-3.13** | **-2.49** | -0.64 | -4.06 | -4.99 | -6.86 | 4.94 | -0.09 | **47.4%** | -1.49 bps | **Losing regime (vol + predator)** |
| `flash_crash` | **-10.14** | +1.12 | **-11.26** | -11.14 | -12.14 | -14.14 | **32.69** | -0.04 | 40.7% | **-4.68 bps** | **Worst inventory crash loss** |
| `extreme_crash` | +15.00 | **-5.43** | **+20.43** | +14.25 | +13.51 | +12.02 | 15.96 | -0.08 | **56.1%** | **-9.55 bps** | **Misleading OU bounce profit; `-5.43` spread capture** |

### Held-Out Generalization Check ([bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md), Seeds `3001..3050`, 50 Unseen Seeds)
- `high_volatility` remains negative: **`-$1.33`** mean (`-$14.68` worst seed, `43.7%` toxic), trailing `AS_SimpleCircuitBreaker` (`+$0.31`).
- `jump_flash_crash` remains negative: **`-$4.48`** mean (`-$182.22` worst seed, `$44.24` mean MaxDD).
- `extreme_crash` flips negative on held-out seeds: **`-$2.67`** mean (`-$416.13` worst seed, `$91.27` mean MaxDD, `$421.63` worst DD), proving the seen-seed `+$15.00` result was luck-driven OU drift.

---

## 2. Structural Root Causes in Live Strategy

1. **`horizon_years = 5e-5` Under-Scales Volatility Spread Term:** $\gamma \sigma^2 \tau$ adds negligible spread widening between `1.0x` and `2.6x` vol until `JumpVolatilityDetector` (`vol_ratio >= 2.8`) or `ToxicityTracker` (`>= 8` settled toxic fills, `500ms+` delayed) intervenes.
2. **Annualized Sharpe Scaling Distortion:** `SHARPE_ANNUALIZATION = 991.36` treats `0.1s` ticks as 1-minute bars (`60x` inflation), making short-sample Sharpe numbers look artificially extreme (`+276` vs raw tick Sharpe `+0.28`).
3. **Zero Adaptive Skew / Momentum / Imbalance Avoidance:** Live `AegisMM` quotes symmetrically around inventory-skewed reservation price without withdrawing the vulnerable side under acute order-book imbalance or staleness warning bands.

---

## 3. Isolated Phase 3B–3F Findings & Uncalibrated Gaps

### Phase 3B (`MarketRegimeDetector`) — Calibration Failure (`AUD-HIGH-01`)
Audited across `seeds 1..5` (`task-2523`):
- `normal_mean_reverting`: **`43.7%` `HIGH_VOLATILITY`** (`GOVT-2Y = 68.0%`, `INFRA-15Y = 34.2%`), `46.5% NORMAL`, `9.9% CALM`.
- `calm`: **`30.7%` `HIGH_VOLATILITY`** (`GOVT-2Y = 45.8%`, `INFRA-15Y = 18.4%`), `44.7% NORMAL`, `24.6% CALM`.
- **Root Cause:** `MarketSimulator` initializes `ewma_var_annual` ~`3.3x` above bond baseline `sigma`, so cross-instrument fixed thresholds false-alarm continuously unless normalized per instrument in `Phase 3G`.

### Phase 3C (`AdaptiveQuoter`) — Behavior Sound, Unconnected
- Correctly adapts across all 10 regimes (`CALM 0.88x` -> `HIGH_VOLATILITY 1.95x` -> `FLASH_CRASH`/`EXTREME_CRASH` `WITHDRAWN` or `RISK_REDUCTION` `bid=0, ask=4` -> `DATA_STALE` `REJECTED`). Not wired to `engine.py`.

### Phase 3D (`AdvancedToxicityAnalyzer`) — Low False Positives, Low Predator Recall (`AUD-HIGH-03`)
Audited across 12 regimes × 5 seeds (`task-2609`):
- Cuts false positives sharply on `calm` (`3/211 = 1.42%` genuine adverse; `202` `RANDOM_NOISE`, `2` `VOLATILITY_DRIVEN_LOSS`, `4` `NORMAL_INVENTORY_MTM`) and `high_volatility` (`35` turbulent fills isolated as `VOLATILITY_DRIVEN_LOSS`).
- Under `predator_flow`, raw `vol_annual` inflates `sigma_500`, depressing adverse detections to `6/249` (`2.4%`, consistent with `3.8%` in `PHASE_3D` report).

### Phase 3E (`CrashAndInventoryProtector`) — Verified Drawdown Reduction, Needs `3G` Tuning
Paired 20-seed comparison (`task-2609`):
- `flash_crash`: Blocked `310` risk-increasing fills while permitting `384` unwinds -> PnL `+$8.46 -> +$11.00`, MaxDD `$27.30 -> $26.32`, Peak Inv `39.2 -> 33.8`.
- `extreme_crash`: Blocked `491` risk-increasing fills while permitting `402` unwinds -> **Mean MaxDD halved (`$94.31 -> $42.07`, `-55.4%`)**, Peak Inv `32.2 -> 25.5`, eliminating drift speculation (`+$23.35 -> +$17.12`).

### Phase 3F (`LatencyExecutionMonitor`) — Causal Separation Verified, Unconnected
- Cleanly distinguishes compute latency from market-data age (`0ms HEALTHY` -> `100ms DEGRADED` -> `250ms HIGH_LATENCY` -> `600ms STALE_DATA` -> `+400ms CLOCK_UNCERTAIN`), and rejects late `CANCEL_ACK` after `FILLED`.

### Phases `3G`, `3H`, `3I` — `NOT IMPLEMENTED`
No combined calibration, Sharpe/drawdown backtest, or full 12-regime regression benchmark exists for the integrated Phase 3 stack.
