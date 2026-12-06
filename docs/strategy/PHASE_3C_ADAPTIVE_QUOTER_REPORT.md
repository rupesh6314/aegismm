# AegisMM — Phase 3C Dynamic Quoting Engine (`AdaptiveQuoter`) Report

- **Date:** 2026-12-06
- **Stage:** Phase 3C — Dynamic Quoting Engine (Strictly Isolated)
- **Status:** **COMPLETE — All 16 test functions (20 required scenarios) and 49/49 total Python tests pass; `mypy --strict app` passes (`0` issues across `18` source files)**
- **Production Strategy Execution Path:** **Unchanged** ([quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/quoter.py), [strategy.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy.py), [engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py), [regime_detector.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/regime_detector.py), [aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env), and [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json) are byte-for-byte unmodified).

---

## 1. Files Created & Baseline Isolation Verification

### New Files Created
- [src/quant-engine/app/adaptive_quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/adaptive_quoter.py) — Isolated `AdaptiveQuoter`, `AdaptiveQuoterConfig`, `AdaptiveQuoteContext`, `AdaptiveQuoteResult`, and `AdaptiveAction`.
- [tests/unit/test_adaptive_quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/tests/unit/test_adaptive_quoter.py) — Deterministic verification covering all 20 required scenarios.
- [docs/strategy/PHASE_3C_ADAPTIVE_QUOTER_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_3C_ADAPTIVE_QUOTER_REPORT.md) — This stage report.

### Confirmation That Production & Baseline Execution Paths Remain Unchanged
Verified via SHA-256 checksums that none of the baseline configuration, strategy, or Phase 3B detector files were modified:

| File | Role | Status | SHA-256 Checksum |
|---|---|---|---|
| [aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env) | Core parameters (`gamma=0.3`, `kappa=25`, `horizon_years=5e-5`, limits) | Unmodified | `c4f0e31dc5ef6e7df474c36c2c109dc50249d1f2247ff31561dddac142757c5c` |
| [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json) | 6-bond fixed-income specs | Unmodified | `39df89a8747b13d44115d1653764b98f42ddb1fa92ecabbf36dad81bfe9bbb45` |
| [src/quant-engine/app/quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/quoter.py) | Baseline `AvellanedaStoikovQuoter` | Unmodified | `8d586882cd211634707eb3dc75fe3ca93043b97e55329df24abd79428efbe92a` |
| [src/quant-engine/app/strategy.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy.py) | Baseline `AegisMMStrategy` | Unmodified | `f116aa1fa049d6fcdea2f4894af1b8b081d93b62a4f13d4d93adf9d611d6f53f` |
| [src/quant-engine/app/engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py) | Production execution loop | Unmodified | `47cfd38b25a5f35529aa3393255ddb8dc21dd77803d641e15b2aa75326881932` |
| [src/quant-engine/app/regime_detector.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/regime_detector.py) | Phase 3B `MarketRegimeDetector` | Unmodified | `55c3d93c4fb156a800be994e4f7c3f42f48ba3b1635a5a4d4e1437beb7ff4e2e` |
| [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json) | Immutable Phase 2 benchmark | Unmodified | `7af60159b55cc7cdb4893a3038a70ac3e859d68aa5edfe6def5db8088f5ea59a` |

---

## 2. Architecture & Design

`AdaptiveQuoter` acts as a pure, isolated wrapper around `AvellanedaStoikovQuoter` without altering its `gamma = 0.30`, `kappa = 25.0`, or `horizon_years = 5e-5` parameters or mutating any caller-supplied `QuoteEvent` or `InstrumentSpec`:

1. **Input & Fail-Closed Validation Gate:** Rejects non-finite prices, volatilities, imbalances, notional/DV01 values, or optional telemetry (`toxic_fill_rate`, `spread_bps`, `book_depth`, markouts), halt/drawdown breaches (`current_drawdown_pct >= 0.15` or `halted=True`), clock skew `> 250ms`, quote staleness (`> 500ms` or `DATA_STALE`), and `freeze_quotes=True` before quoting.
2. **Baseline Quote Delegation:** Consumes an explicit caller-supplied `base_quote` via immutable copy (`round_to_tick` + fresh `QuoteEvent`), or delegates to an untouched `AvellanedaStoikovQuoter` instance.
3. **Recovery Hysteresis State Machine (`_SymbolRecoveryState`):** Crises (`PRICE_JUMP`, `FLASH_CRASH`, `EXTREME_CRASH`, `DATA_STALE`) reset `recovery_progress = 0.0` and arm `cooldown_rem = recovery_hold_ticks`. Non-crash stress (`HIGH_VOLATILITY`, `TOXIC_FLOW`, `LIQUIDITY_STRESS`) is classified as `DEFENSIVE` on initial entry and caps any concurrent post-crisis recovery at `<= 0.50`. Healthy recovery (`CALM` / `NORMAL`) counts down `cooldown_rem` before ramping `recovery_progress` linearly over `recovery_ramp_ticks`.
4. **Spread & Size Adaptation + DV01 Skew:** Computes adjusted `reservation_price`, `half_spread`, `bid_size`, and `ask_size`.
5. **Output Invariant Gate (`_validate_output_quote`):** Verifies finite prices/YTM/DV01, `0 < bid_price < ask_price`, non-negative integer sizes, `inventory +/- size` within `[-max_inventory, +max_inventory]`, portfolio gross notional `<= 55,000` (while permitting risk-reducing unwinds), and `quote_age_ms <= 500ms`. Recomputes exact Newton-Raphson `bid_ytm_pct`, `ask_ytm_pct`, and `spread_bps`.

---

## 3. Decision Rules, Spread/Size Logic, and Inventory/DV01 Treatment

### 3.1 Regime Decision Table (`AdaptiveAction`)

| Effective Regime / Condition | Spread Mult Base | Base Size Mult | Risk-Reduction / Withdrawal Behavior |
|---|---:|---:|---|
| `CALM` (telemetry complete) | `0.88x` | `1.15x` | `COMPETITIVE`; respects `min_fee_edge_bps = 1.5` floor & tick size |
| `NORMAL` | `1.00x` | `1.00x` | `STANDARD` 2-sided quoting |
| Unknown (`regime_decision=None`) | `>= 1.20x` | `<= 0.80x` | Treated conservatively as `NORMAL` + caution (never `CALM`) |
| `PREDATOR_FLOW` | `1.50x` | `0.50x` | `DEFENSIVE` / `SELECTIVE_WITHDRAW`; vulnerable imbalanced side throttled `0.35x` |
| `LIQUIDITY_STRESS` | `1.75x` | `0.45x` | `DEFENSIVE`; scales size proportionally with `book_depth / baseline_book_depth` |
| `HIGH_VOLATILITY` | `1.95x` | `0.45x` | `DEFENSIVE`; adds `0.22*(vol_ratio - 1.25)` + `0.30*(vol_accel - 1.15)` |
| `TOXIC_FLOW` | `2.20x` | `0.35x` | `DEFENSIVE` / `SELECTIVE_WITHDRAW`; pulls vulnerable side (`0`) when `|imb| >= 0.55` & `markout <= -2.0bps` |
| `PRICE_JUMP` | `2.80x` | unwind only | `WITHDRAWN` if flat; `RISK_REDUCTION` (unwind-only) if `inventory != 0` |
| `FLASH_CRASH` | `3.20x` | unwind only | `WITHDRAWN` if flat; `RISK_REDUCTION` (risk-increasing side `= 0`) |
| `EXTREME_CRASH` | `4.00x` | unwind only | `WITHDRAWN` if flat; `RISK_REDUCTION` emergency unwind only |
| `DATA_STALE` / `age > 500ms` | — | `0` | `REJECTED` (`quote=None`), arms recovery cooldown |

### 3.2 Additional Modulators & Telemetry Guards
- **Missing Telemetry Safeguard:** Whenever `toxic_fill_rate is None`, `settled_toxic_samples < 8`, `toxicity_stale=True`, `overdue_unsettled_count > 0`, `spread_bps is None`, or `book_depth is None`, `spread_mult >= 1.15x` and `base_size_mult <= 0.80x` are enforced (with `+0.15` per overdue probe).
- **Soft Latency Defense:** Inside `(120ms, 500ms]`, spreads add up to `+0.65x` and sizes scale down to `0.40x` continuously before hard rejection at `> 500ms`.
- **Inventory & Fixed-Income DV01 Skew:**
  - Symbol DV01 skew: `-(position_dv01 * 1.4 * tick_size)` shifts reservation price proportionally to the bond's actual dollar duration (`unit_dv01 * inventory`) rather than raw units/prices alone.
  - Cross-instrument portfolio DV01 skew: `-(clamp(portfolio_net_dv01 / 25.0, -2, 2) * (unit_dv01 / 0.04) * 0.8 * tick_size)` propagates aggregate portfolio duration pressure across correlated bonds.
  - Flow-imbalance skew: `clamp(imbalance, -1, 1) * 1.5 * tick_size` (amplified `1.5x` under adverse markouts).
  - Risk-increasing quote sizes scale down by `(1 - 0.35 * max(sym_dv01_util, port_dv01_util)) * (1 - 0.65 * inv_ratio)`, throttle risk-increasing side to `0` at `>= 85%` of `max_inventory`, and clamp strictly inside `max_notional_exposure = $55,000` (while permitting risk-reducing unwinds).

---

## 4. Phase 3B Detector Calibration Investigation (Empirical Volatility Analysis)

Per Phase 3C Rule B, the volatility misclassification identified in Phase 3B (`44%` of `normal_mean_reverting` ticks tagged as `HIGH_VOLATILITY`) was investigated empirically across all 6 instruments in `REGIMES_12` (`seed=1`) **without modifying [regime_detector.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/regime_detector.py)**:

| Symbol | `base_vol_annual` | `calm` Median `vol_ratio` (p90) | `normal_mean_reverting` Median `vol_ratio` (p90) | `high_volatility` Median `vol_ratio` (p90) |
|---|---:|---:|---:|---:|
| `GOVT-2Y` | `0.025` | `3.49x` (`6.21x`) | `4.27x` (`9.06x`) | `11.26x` (`15.37x`) |
| `NBFC-AA-3Y` | `0.065` | `1.06x` (`2.16x`) | `1.54x` (`2.54x`) | `4.56x` (`5.70x`) |
| `CORP-AAA-5Y` | `0.048` | `1.58x` (`2.54x`) | `2.71x` (`4.12x`) | `6.34x` (`9.47x`) |
| `PSU-AAA-7Y` | `0.044` | `2.43x` (`3.84x`) | `2.85x` (`4.49x`) | `6.35x` (`8.40x`) |
| `GOVT-10Y` | `0.040` | `1.96x` (`3.02x`) | `2.34x` (`3.55x`) | `6.46x` (`8.91x`) |
| `INFRA-15Y` | `0.055` | `1.05x` (`2.24x`) | `1.04x` (`1.38x`) | `4.56x` (`7.75x`) |

### Root Cause
In `MarketSimulator`, `ewma_var_annual` (`lam = 0.92`) divides squared tick log-returns (which reflect Brownian noise *plus* `OU mean_reversion_kappa * (ref_price - fair_value) * dt_sim` and tick rounding) by `SIM_EFFECTIVE_DT_YEARS = 1/982800`. This introduces a **`3.3x` cross-instrument baseline offset** when `vol_annual` is divided directly by nominal `spec.base_vol_annual` (`GOVT-2Y` sits at `3.49x` in calm markets vs `INFRA-15Y` at `1.05x`). However, within each bond, the separation between `normal` median (`1.04x–4.27x`) and `high_volatility` median (`4.56x–11.26x`) stays consistent (`2.2x–4.4x` relative jump).

### Candidate Calibration Approaches for Phase 3G Experiments
1. **Per-instrument online volatility baseline:** Maintain a slow rolling/EWMA baseline `baseline_vr_i` per bond (`alpha ~ 0.01–0.02`, initialized from warm-up calm/normal ticks) and score `relative_vol_ratio = raw_vr_i / max(1.0, baseline_vr_i)`.
2. **Fast-to-slow EWMA volatility ratios:** Compare `ewma_fast_vol / ewma_slow_vol` so scale-invariant spikes (`2.0x+`) fire regardless of nominal `base_vol_annual` level.
3. **Robust rolling median / MAD normalization:** Normalize current `vol_ratio` as a robust z-score `(vr - median(vr_window)) / (1.4826 * MAD + eps)` across the instrument's trailing window to ignore isolated outliers without baseline drift.
4. **False-positive-bounded hysteresis:** Sweep `(high_vol_ratio_low, confirm_ticks)` over `DEV_SEEDS (1..20)` in Phase 3G with an explicit normal-regime false-positive constraint (`<= 5%` `HIGH_VOLATILITY` occupancy on `calm` and `normal_mean_reverting`).

---

## 5. Automated Tests & Regression Verification

Verified after final edit:
- **Strict Type Check (`mypy --strict app` in `src/quant-engine`):** `Success: no issues found in 18 source files`
- **Phase 3C Adaptive Quoter Suite (`pytest -c pyproject.toml ../../tests/unit/test_adaptive_quoter.py -v`):** **`16 passed in 0.30s`** covering all 20 required scenarios:
  - Scenarios 1–10: `CALM`, `NORMAL`, `HIGH_VOLATILITY`, `PRICE_JUMP`, `PREDATOR_FLOW`, `TOXIC_FLOW`, `LIQUIDITY_STRESS`, `FLASH_CRASH`, `EXTREME_CRASH`, `DATA_STALE`
  - Scenarios 11–13: Long inventory, short inventory, high symbol & portfolio DV01 exposure
  - Scenarios 14–16: Missing toxicity telemetry, missing liquidity telemetry, unknown regime, non-finite inputs
  - Scenarios 17–20: Max inventory/notional/drawdown enforcement, crash recovery hysteresis ramp, deterministic execution, zero mutation of inputs/base quoter
- **Full Python Test Suite (`pytest -c pyproject.toml -v` in `src/quant-engine`):** **`49 passed, 1 warning in 40.36s`** (`0` failed, `0` skipped — includes all `16` Phase 3C tests, `10` Phase 3B regime detector tests, and all `23` Phase 1/2 unit and chaos tests).

---

## 6. Stage Gate

**Phase 3C is COMPLETE.** Production execution remains untouched and detector calibration/threshold tuning is deferred strictly to Phase 3G. Awaiting explicit approval before starting **Phase 3D (Advanced Toxicity and Adverse-Selection Defense)**.
