# AegisMM — Phase 3A Baseline Reproduction Report

- **Date:** 2026-12-06
- **Phase Gate:** Phase 3A (Baseline Reproduction Only — No Strategy Changes Applied)
- **Status:** **PASS — Bit-for-bit reproduction across all 1,440 episodes (2,304 scalar cells, 0 diffs)**
- **Configuration Hash (`load_quant_config().config_hash`):** `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`

---

## 1. Phase 2 Baseline Artifact & Hash Inventory

All existing Phase 2 baseline artifacts, benchmark scripts, and configuration files were verified prior to and after reproduction. None of the Phase 2 baseline files were modified or overwritten.

| Artifact / File | Status | Size (bytes) | SHA-256 Checksum |
|---|---:|---:|---|
| [aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env) | Verified (Unmodified) | 1,197 | `c4f0e31dc5ef6e7df474c36c2c109dc50249d1f2247ff31561dddac142757c5c` |
| [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json) | Verified (Unmodified) | 2,122 | `39df89a8747b13d44115d1653764b98f42ddb1fa92ecabbf36dad81bfe9bbb45` |
| [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json) | Verified (Unmodified) | 85,313 | `7af60159b55cc7cdb4893a3038a70ac3e859d68aa5edfe6def5db8088f5ea59a` |
| [docs/strategy/PHASE_2_BASELINE_STRATEGY_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_2_BASELINE_STRATEGY_REPORT.md) | Verified (Unmodified) | 10,658 | `e7454b7d295ec0296c9b950309d294a25e806e2b9d3fe5aa0a81da0c5cc2e753` |
| [docs/performance/PHASE_2_DATABASE_BENCHMARK.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/performance/PHASE_2_DATABASE_BENCHMARK.md) | Verified (Unmodified) | 8,666 | `9c90896a1fb43d37411389af4c5aaddfa2f7f2d4b0dec6765cc3412c21a7bef6` |
| [docs/tournament/REQUIREMENTS_GAP_ANALYSIS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/tournament/REQUIREMENTS_GAP_ANALYSIS.md) | Verified (Unmodified) | 7,160 | `8d8fe39ab68babccc8c524a83e612e0030571a1a34181049d70f66d5505401bc` |
| [src/quant-engine/app/strategy_bench.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy_bench.py) | Verified (Unmodified) | 46,814 | `7baf3f8754ec9909b7665afc6d516dec5bb0d3f98f655527a272ba1df80cf264` |
| [scripts/run_phase2_strategy_validation.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/run_phase2_strategy_validation.py) | Verified (Unmodified) | 25,996 | `f6ee30ef2b350465c00769b7509a18b9552110a8e2827e749c809ca83477b6bd` |
| [scripts/run_bench.mjs](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/run_bench.mjs) | Verified (Unmodified) | 27,074 | `4d6c6f040714f6063dba179bc7fd622e564a5e5a54eee0f4952959d994fb476c` |
| `docs/audit/PHASE_2_COMPLETION_REPORT.md` | **Not present on disk** | — | Missing from `docs/audit/` (Phase 2 artifacts present are `PHASE_2_DATABASE_BENCHMARK.md`, `PHASE_2_BASELINE_STRATEGY_REPORT.md`, `REQUIREMENTS_GAP_ANALYSIS.md`, and `bench/phase2_baseline_strategy.json`). |

---

## 2. Recorded Baseline Strategy & Risk Configuration

Loaded directly from `load_quant_config()` ([aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env) + [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json)):

- **Config Hash:** `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`
- **Risk & Gateway Limits:**
  - `initial_capital`: `10000.0`
  - `default_max_inventory`: `150`
  - `max_inventory_by_symbol`: `{'CORP-AAA-5Y': 150, 'GOVT-10Y': 200, 'GOVT-2Y': 250, 'INFRA-15Y': 120, 'NBFC-AA-3Y': 100, 'PSU-AAA-7Y': 150}`
  - `max_notional_exposure`: `55000.0`
  - `max_drawdown_pct`: `0.15` (`$1,500.00` halt latch)
  - `max_quote_age_ms`: `500.0`
  - `max_clock_skew_ms`: `250.0`
  - `fat_finger_mode`: `'price_pct'`, `max_price_band_pct`: `0.05`, `max_yield_band_bps`: `50.0`
  - `warn_toxic_fill_rate`: `0.25`, `max_toxic_fill_rate`: `0.45` (min settled samples: `TOXIC_MIN_SAMPLES = 8`, markout threshold: `1.5 bps`)
- **Quoting & Jump Parameters:**
  - `gamma`: `0.3`
  - `kappa`: `25.0`
  - `horizon_years`: `5e-05`
  - `mean_reversion_kappa`: `8.0`
  - `tick_interval_sec`: `0.1`
  - `inv_throttle_ratio`: `0.85`, `inv_soft_skew_ratio`: `0.5`
  - `jump_vol_ratio_trigger`: `2.8`, `jump_return_zscore_trigger`: `100.0`, `jump_pause_ticks`: `3`, `jump_cooldown_ticks`: `10`, `jump_widen_mult`: `2.5`
- **Benchmark Parameters ([strategy_bench.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy_bench.py), [run_phase2_strategy_validation.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/run_phase2_strategy_validation.py)):**
  - Paired seeds: `1..20` (`20` episodes per regime per strategy)
  - Episode length: `100` ticks at `dtSec = 0.1` (`10s` per episode)
  - `simEffectiveDtYears`: `1.0175010175010174e-06` (`(0.1 * 60) / (252 * 6.5 * 3600)`)
  - `sharpeAnnualizationFactor`: `991.3626985114985`
  - Fee sensitivity formula applied post-episode: `net_pnl = total_pnl - (fee_bps * 1e-4 * turnover)` for `fee_bps` in `{0.0, 0.5, 1.0, 2.0}`

---

## 3. Isolated Reproduction Execution & Cell-by-Cell Verification

- **Execution Method:** Imported [scripts/run_phase2_strategy_validation.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/run_phase2_strategy_validation.py) (`generate_regime_path`, `run_validation_episode`, `_build_strategy_factories`, `REGIMES_12`, `SEEDS`) into an isolated scratch runner (`phase3a_repro_baseline.py`) in the conversation scratch directory and wrote telemetry to `scratch/phase3a_repro_baseline.json` so [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json) remained untouched.
- **Scale Executed:** `12` regimes × `20` seeds (`1..20`) × `6` strategies = **`1,440` episodes** completed in `29.42s`.
- **Cell-by-Cell Diff Result vs. [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json):**
  - Metadata fields (`configHash`, `seeds`, `ticksPerEpisode`, `dtSec`, `sharpeAnnualizationFactor`, `simEffectiveDtYears`): **Exact match (0 diffs)**
  - Regime × Strategy × Metric cells compared: **`2,304` cells** across `12` regimes and `6` strategies
  - **Diff count:** **`0`**
  - **Maximum absolute difference:** **`0.0`**

### 3.1 Reproduced `AegisMM` 12-Regime Baseline Matrix (20-Seed Mean)

| Regime | Total PnL | Spread Capture | Drift / Inv PnL | Net @0.5bps | Net @1.0bps | Net @2.0bps | Max DD | Scaled Sharpe | Toxic Rate | +500ms Markout | Turnover |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `calm` | +13.04 | +13.47 | -0.44 | +11.03 | +9.02 | +5.00 | 3.05 | +276.72 | 13.1% | +3.39 bps | $40,178.5 |
| `normal_mean_reverting` | +12.64 | +12.35 | +0.29 | +10.53 | +8.41 | +4.19 | 2.57 | +295.97 | 20.0% | +3.09 bps | $42,263.2 |
| `high_volatility` | -3.67 | -3.27 | -0.40 | -4.31 | -4.96 | -6.25 | 4.72 | -125.63 | 53.4% | -2.58 bps | $12,945.8 |
| `sudden_price_jumps` | -0.19 | +8.06 | -8.25 | -2.06 | -3.93 | -7.67 | 48.36 | -0.11 | 31.5% | +2.63 bps | $37,390.5 |
| `flash_crash` | -10.14 | +1.12 | -11.26 | -11.14 | -12.14 | -14.14 | 32.69 | -37.40 | 40.7% | -4.68 bps | $19,992.2 |
| `extreme_crash` | +15.00 | -5.43 | +20.43 | +14.25 | +13.51 | +12.02 | 15.96 | -77.91 | 56.1% | -9.55 bps | $14,903.3 |
| `predator_flow` | +10.14 | +9.59 | +0.55 | +8.24 | +6.35 | +2.55 | 1.94 | +248.81 | 26.8% | +2.37 bps | $37,946.6 |
| `noise_flow_only` | +15.34 | +15.02 | +0.32 | +13.64 | +11.93 | +8.51 | 2.48 | +310.29 | 6.2% | +4.54 bps | $34,152.3 |
| `high_latency` | +0.36 | +0.61 | -0.26 | +0.21 | +0.07 | -0.23 | 2.23 | -1.79 | 15.4% | +1.56 bps | $2,909.7 |
| `packet_loss` | +10.48 | +10.33 | +0.15 | +8.47 | +6.46 | +2.43 | 2.25 | +253.02 | 24.9% | +2.52 bps | $40,276.3 |
| `combined_vol_predator` | -3.13 | -2.49 | -0.64 | -4.06 | -4.99 | -6.86 | 4.94 | -93.18 | 47.4% | -1.49 bps | $18,662.9 |
| `combined_latency_adverse` | +2.96 | +2.30 | +0.67 | +1.23 | -0.51 | -3.98 | 3.11 | +56.18 | 40.8% | +0.47 bps | $34,737.4 |

### 3.2 Reproduced 6-Strategy Total PnL Matrix (Exact Match to Stored Phase 2 Baseline)

| Regime | `AegisMM` | `AS_SimpleCircuitBreaker` | `AS_NoDefense` | `AS_NoDefense_KillSwitch` | `NaiveWithGuards` | `NaiveFixedSpread` |
|---|---:|---:|---:|---:|---:|---:|
| `calm` | +13.04 | +8.94 | +11.02 | +11.02 | +12.43 | +12.43 |
| `normal_mean_reverting` | +12.64 | +7.36 | +4.16 | +4.16 | +8.44 | +8.44 |
| `high_volatility` | -3.67 | +1.72 | -71.22 | -71.22 | -8.99 | -8.99 |
| `sudden_price_jumps` | -0.19 | -36.70 | -303.05 | -303.05 | -130.81 | -130.81 |
| `flash_crash` | -10.14 | -32.46 | -326.29 | -326.29 | -387.87 | -387.87 |
| `extreme_crash` | +15.00 | -113.56 | -3,081.99 | -2,147.47 | -3,417.95 | -6,667.25 |
| `predator_flow` | +10.14 | +6.76 | +0.48 | +0.48 | +2.54 | +2.54 |
| `noise_flow_only` | +15.34 | +8.86 | +13.14 | +13.14 | +13.95 | +13.95 |
| `high_latency` | +0.36 | +7.25 | -0.95 | -0.95 | +0.12 | -25.40 |
| `packet_loss` | +10.48 | +5.16 | -2.05 | -2.05 | +5.12 | +4.99 |
| `combined_vol_predator` | -3.13 | +0.53 | -59.25 | -59.25 | -14.88 | -14.88 |
| `combined_latency_adverse` | +2.96 | +3.22 | -20.45 | -20.45 | -32.48 | -32.98 |

---

## 4. Automated Test Suite Verification

Executed `pytest -c pyproject.toml -v` in `src/quant-engine`:
- **Result:** `23 passed, 1 warning in 50.16s` (0 failed, 0 skipped), including `test_strategy_same_seed_gives_identical_results` and `test_bench_output_reproducible_for_fixed_seeds` in [test_strategy_bench_repro.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/tests/unit/test_strategy_bench_repro.py).

---

## 5. Phase 3A Gate Decision & Next Step

- **Phase 3A Gate Status:** **COMPLETE & VERIFIED**
- All baseline files and checksums remain intact, the `1,440`-episode Phase 2 baseline reproduced with `0` numeric/scalar discrepancies across all `2,304` cells, and all `23` Python unit and chaos tests pass.
- **STOPPING HERE:** Per Phase 3 gating rules, no strategy optimization (`Phase 3B`–`3K`) has been started. Awaiting explicit user approval before beginning **Phase 3B (Online Regime & Flow Classification Engine)**.
