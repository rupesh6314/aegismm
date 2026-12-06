# AegisMM — Phase 2D Baseline Market-Making Strategy Validation Report

- **Date:** 2026-12-06
- **Runner:** [scripts/run_phase2_strategy_validation.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/run_phase2_strategy_validation.py) -> raw telemetry [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json)
- **Configuration Under Test:** Unmodified `aegis.env` & `instruments.json` (`configHash = 269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`, `gamma = 0.30`, `kappa = 25.0`, `horizon_years = 5e-5`, `initial_capital = 10,000`, `max_drawdown_pct = 0.15`, `jump_vol_ratio_trigger = 2.8`, `toxic_min_samples = 8`, `warn = 0.25`, `max = 0.45`). Zero strategy parameters were tuned in Phase 2.
- **Scale:** `12` market regimes × `20` paired deterministic seeds (`1..20`) × `6` strategies = **`1,440` 100-tick (`10s`) episodes** using `MarketSimulator`, `ToxicityTracker` (DV01-normalized peer curve benchmark), and `evaluate_fill_python_port`.

---

## 1. Executive Assessment (Honest Verdict)

AegisMM (`Avellaneda-Stoikov + JumpVolatilityDetector + ToxicityTracker + InvariantValidator`) **successfully protects capital against catastrophic blowups** compared with unguarded `AS_NoDefense` (`-$3,081.99` in extreme crash, `-$326.29` in flash crash, `-$59.25` in combined vol/predator) and generates **genuine, fee-resilient spread-capture profit** in `calm` (`+$13.04`), `normal_mean_reverting` (`+$12.64`), `noise_flow_only` (`+$15.34`), `predator_flow` (`+$10.14`), and `packet_loss` (`+$10.48`).

However, **baseline AegisMM is NOT universally profitable across hostile regimes**:
1. It **loses money** in **`high_volatility` (`-$3.67`, `53.4%` toxic fills)**, **`combined_vol_predator` (`-$3.13`, `47.4%` toxic fills)**, **`flash_crash` (`-$10.14`)**, and **`sudden_price_jumps` (`-$0.19` gross / `-$3.93` at 1 bps fee)**.
2. Its apparent **`+$15.00` profit in `extreme_crash` is NOT spread capture**: gross spread capture at fill is **negative (`-$5.43`, `m500 = -9.55 bps`, `56.1%` toxic rate)**, masked by **`+$20.43` of favorable simulated OU mean-reversion inventory drift**.
3. Its `+$2.96` gross profit in **`combined_latency_adverse`** (`350ms` lag, `pred=3.0`) **flips negative (`-$0.51`) at just `1.0 bps` transaction fee**.
4. In **`high_latency` (`600ms > maxQuoteAgeMs=500ms`)**, `STALE_QUOTE_TTL` shuts down 99% of quoting (`3.5` fills, `+$0.36`, `0.58%` fill rate).

---

## 2. Sharpe Annualization Assumption Warning

Existing [strategy_bench.py](file:///c:/Users/rupes/Downloads/New%20folder (3)/src/quant-engine/app/strategy_bench.py#L67-L68) defines:
`SIM_EFFECTIVE_DT_YEARS = (0.1 * 60.0) / (252 * 6.5 * 3600) = 1 / 982800`, giving **`SHARPE_ANNUALIZATION = 991.36`**. This treats each `0.1s` tick as a `1-minute` bar (`60x` time-scaling). Over `100`-tick (`10s`) episodes, scaled Sharpe values (`+276` to `+310`) overstate statistical significance; **raw per-tick Sharpe (`shRaw`, e.g. `+0.28` in `calm`, `-0.13` in `high_volatility`)** is reported alongside scaled Sharpe below.

---

## 3. AegisMM Full 12-Regime Metric Matrix (Mean Across 20 Seeds)

### Table 3A: PnL, Spread vs. Drift Decomposition, Fees & Risk
| Regime | Total PnL | Realized | Unrealized | Spread Capture | Drift / Inv PnL | Net @0.5bps | Net @1.0bps | Net @2.0bps | Max DD | Scaled Sharpe | Raw Tick Sharpe | Halted % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `calm` | **+13.04** | +9.52 | +3.52 | **+13.47** | -0.44 | +11.03 | +9.02 | +5.00 | 3.05 | +276.72 | +0.28 | 0% |
| `normal_mean_reverting` | **+12.64** | +9.26 | +3.38 | **+12.35** | +0.29 | +10.53 | +8.41 | +4.19 | 2.57 | +295.97 | +0.30 | 0% |
| `high_volatility` | **-3.67** | -3.67 | +0.00 | **-3.27** | -0.40 | -4.31 | -4.96 | -6.25 | 4.72 | -125.63 | -0.13 | 0% |
| `sudden_price_jumps` | **-0.19** | -4.70 | +4.51 | **+8.06** | -8.25 | -2.06 | -3.93 | -7.67 | 48.36 | -0.11 | -0.00 | 0% |
| `flash_crash` | **-10.14** | -14.89 | +4.75 | **+1.12** | -11.26 | -11.14 | -12.14 | -14.14 | 32.69 | -37.40 | -0.04 | 0% |
| `extreme_crash` *(drift-driven)* | **+15.00** | +15.00 | +0.00 | **-5.43** | **+20.43** | +14.25 | +13.51 | +12.02 | 15.96 | -77.91 | -0.08 | 0% |
| `predator_flow` | **+10.14** | +8.51 | +1.63 | **+9.59** | +0.55 | +8.24 | +6.35 | +2.55 | 1.94 | +248.81 | +0.25 | 0% |
| `noise_flow_only` | **+15.34** | +10.33 | +5.01 | **+15.02** | +0.32 | +13.64 | +11.93 | +8.51 | 2.48 | +310.29 | +0.31 | 0% |
| `high_latency` (`600ms`) | **+0.36** | +0.16 | +0.20 | **+0.61** | -0.26 | +0.21 | +0.07 | -0.23 | 2.23 | -1.79 | -0.00 | 0% |
| `packet_loss` (`25%`) | **+10.48** | +8.14 | +2.34 | **+10.33** | +0.15 | +8.47 | +6.46 | +2.43 | 2.25 | +253.02 | +0.26 | 0% |
| `combined_vol_predator` | **-3.13** | -3.12 | -0.01 | **-2.49** | -0.64 | -4.06 | -4.99 | -6.86 | 4.94 | -93.18 | -0.09 | 0% |
| `combined_latency_adverse` | **+2.96** | +2.60 | +0.36 | **+2.30** | +0.67 | +1.23 | **-0.51** | **-3.98** | 3.11 | +56.18 | +0.06 | 0% |

### Table 3B: Microstructure, Markouts, Utilization & Shock Recovery
| Regime | Fills (Buy / Sell) | Uptime % | Fill Rate % | Quote:Fill | Toxic Rate % | +100ms (bps) | +500ms (bps) | +1000ms (bps) | Mean / Peak Inv Util | Mean / Peak \|DV01\| | Peak Cap Util % | Turnover | Recovery Ticks (Unrec / 20) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|---|---|
| `calm` | 48.0 (23.4 / 24.6) | 100.0% | 7.99% | 12.8 | 13.1% | +3.40 | +3.39 | +3.53 | 5.5% / 9.6% | 1.40 / 3.23 | 89.5% | 4.02x | N/A |
| `normal_mean_reverting` | 50.1 (25.2 / 24.9) | 100.0% | 8.36% | 12.4 | 20.0% | +3.02 | +3.09 | +2.92 | 4.4% / 7.7% | 1.19 / 2.81 | 72.9% | 4.23x | N/A |
| `high_volatility` | 15.4 (7.7 / 7.7) | 100.0% | 2.57% | 42.5 | **53.4%** | -2.67 | -2.58 | -3.09 | 0.4% / 3.0% | 0.13 / 1.15 | 28.4% | 1.29x | N/A |
| `sudden_price_jumps` | 43.7 (21.6 / 22.1) | 94.0% | 7.28% | 18.2 | 31.5% | +1.76 | +2.63 | -4.17 | 2.8% / 5.8% | 0.65 / 1.95 | 55.5% | 3.74x | 1.33 (13 unrec) |
| `flash_crash` | 23.9 (11.8 / 12.1) | 94.0% | 3.98% | 31.8 | 40.7% | -3.04 | -4.68 | -7.32 | 1.3% / 4.1% | 0.43 / 1.55 | 39.3% | 2.00x | 1.00 (18 unrec) |
| `extreme_crash` | 17.9 (8.9 / 8.9) | 91.0% | 2.98% | 34.5 | **56.1%** | -3.44 | -9.55 | +5.36 | 0.3% / 3.7% | 0.10 / 1.06 | 34.6% | 1.49x | 1.00 (17 unrec) |
| `predator_flow` | 45.4 (22.5 / 22.9) | 100.0% | 7.57% | 17.1 | 26.8% | +2.33 | +2.37 | +2.50 | 3.2% / 6.3% | 0.76 / 2.14 | 60.7% | 3.79x | N/A |
| `noise_flow_only` | 41.1 (21.6 / 19.5) | 100.0% | 6.86% | 14.9 | 6.2% | +4.37 | +4.54 | +4.48 | 6.4% / 10.5% | 1.59 / 3.16 | 101.3% | 3.42x | N/A |
| `high_latency` | 3.5 (1.6 / 1.9) | 100.0% | 0.58% | 248.1 | 15.4% | +2.15 | +1.56 | +0.98 | 2.5% / 2.6% | 0.82 / 0.88 | 24.4% | 0.29x | N/A |
| `packet_loss` | 47.8 (24.1 / 23.6) | 100.0% | 7.97% | 13.4 | 24.9% | +2.59 | +2.52 | +2.62 | 3.4% / 6.6% | 0.81 / 2.33 | 62.5% | 4.03x | N/A |
| `combined_vol_predator` | 22.1 (11.1 / 11.1) | 100.0% | 3.68% | 32.3 | **47.4%** | -1.47 | -1.49 | -1.79 | 0.6% / 3.6% | 0.20 / 1.25 | 33.9% | 1.87x | N/A |
| `combined_latency_adverse` | 40.9 (20.3 / 20.6) | 100.0% | 6.81% | 19.4 | 40.8% | +0.37 | +0.47 | +0.18 | 2.1% / 5.8% | 0.64 / 2.11 | 54.7% | 3.47x | N/A |

---

## 4. Baseline Strategy Comparison (Selected Hostile & Clean Regimes)

| Regime | `AegisMM` (Total / SpreadCap / DD) | `AS_SimpleCB` | `AS_NoDefense` | `AS_NoDef_KS` | `NaiveWithGuards` | `NaiveFixedSpread` |
|---|---|---|---|---|---|---|
| `calm` | **+13.04** / +13.47 / 3.05 | +8.94 / +9.70 / 2.53 | +11.02 / +10.88 / 3.16 | +11.02 / +10.88 / 3.16 | +12.43 / +13.73 / 3.64 | +12.43 / +13.73 / 3.64 |
| `normal_mean_reverting` | **+12.64** / +12.35 / 2.57 | +7.36 / +7.95 / 3.69 | +4.16 / +4.07 / 4.21 | +4.16 / +4.07 / 4.21 | +8.44 / +9.29 / 6.02 | +8.44 / +9.29 / 6.02 |
| `high_volatility` | **-3.67** / -3.27 / 4.72 | **+1.72** / +0.81 / 2.37 | -71.22 / -70.70 / 71.83 | -71.22 / -70.70 / 71.83 | -8.99 / -12.86 / 21.35 | -8.99 / -12.86 / 21.35 |
| `sudden_price_jumps` | **-0.19** / +8.06 / 48.36 | -36.70 / -65.57 / 75.31 | -303.05 / -309.61 / 308.77 | -303.05 / -309.61 / 308.77 | -130.81 / -295.45 / 207.46 | -130.81 / -295.45 / 207.46 |
| `flash_crash` | **-10.14** / +1.12 / 32.69 | -32.46 / -18.91 / 77.44 | -326.29 / -316.52 / 328.11 | -326.29 / -316.52 / 328.11 | -387.87 / -294.30 / 405.28 | -387.87 / -294.30 / 405.28 |
| `extreme_crash` | **+15.00** / **-5.43** / 15.96 | -113.56 / +0.56 / 145.71 | -3081.99 / -3110.69 / 3082.46 | -2147.47 / -1777.74 / 2150.98 | -3417.95 / -1047.68 / 3436.22 | -6667.25 / -3083.18 / 6691.40 |
| `predator_flow` | **+10.14** / +9.59 / 1.94 | +6.76 / +5.76 / 2.62 | +0.48 / -0.21 / 4.90 | +0.48 / -0.21 / 4.90 | +2.54 / +1.50 / 9.65 | +2.54 / +1.50 / 9.65 |
| `high_latency` (`600ms`) | +0.36 / +0.61 / 2.23 | **+7.25** / +6.77 / 2.56 | -0.95 / -0.35 / 6.00 | -0.95 / -0.35 / 6.00 | +0.12 / -0.07 / 3.65 | -25.40 / -17.90 / 35.80 |
| `packet_loss` (`25%`) | **+10.48** / +10.33 / 2.25 | +5.16 / +5.27 / 2.62 | -2.05 / -1.65 / 5.86 | -2.05 / -1.65 / 5.86 | +5.12 / +3.10 / 7.39 | +4.99 / +3.03 / 7.42 |
| `combined_vol_predator` | **-3.13** / -2.49 / 4.94 | **+0.53** / +1.16 / 4.73 | -59.25 / -59.30 / 59.88 | -59.25 / -59.30 / 59.88 | -14.88 / -10.04 / 25.05 | -14.88 / -10.04 / 25.05 |
| `combined_latency_adverse` | +2.96 / +2.30 / 3.11 | **+3.22** / +2.46 / 3.59 | -20.45 / -20.47 / 22.23 | -20.45 / -20.47 / 22.23 | -32.48 / -35.19 / 41.12 | -32.98 / -35.51 / 41.72 |

---

## 5. Root Causes Behind Baseline Losses (Diagnostic Input for Future Phase 3)

1. **`horizon_years = 5e-5` Under-Scales Volatility Term $\gamma \sigma_p^2 \tau$:** Because $\tau = 5 \times 10^{-5}$ is tiny, AS spread barely widens between `vol_mult=1.0` and `vol_mult=2.6`, leaving quotes wide open to predator snipes until `ToxicityTracker` accumulates `8` settled toxic fills (`500ms+` lag) or `vol_ratio >= 2.8` trips.
2. **Threshold Blind Spot Below `jump_vol_ratio_trigger = 2.8`:** `AS_SimpleCircuitBreaker` outperforms `AegisMM` in `high_volatility` (`+1.72` vs `-3.67`) and `combined_vol_predator` (`+0.53` vs `-3.13`) simply because its `2.2` vol multiplier threshold pauses earlier than `2.8`.
3. **Symmetric Quoting Under Momentum / Toxic Flow:** `AegisMM` does not skew reservation price away from short-term price momentum (`momentum_bps` / order-book imbalance), letting informed predators pick off the stale side repeatedly before cooldown.
4. **No Inventory Holding Cost / Flat-End Penalty in Evaluator:** Mean `mean_inv_util_pct` stays conservative (`0.3%`–`6.4%`), yet shocks leave residual unrecovered positions across 13–18/20 episodes within 100 ticks.
