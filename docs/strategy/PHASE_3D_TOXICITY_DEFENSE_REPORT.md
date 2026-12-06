# AegisMM — Phase 3D Advanced Toxicity & Adverse-Selection Defense Report

- **Date:** 2026-12-06
- **Stage:** Phase 3D — Advanced Toxicity & Adverse-Selection Defense (Detection Separated from Production Execution)
- **Status:** **COMPLETE — Python pytest `54/54`, `mypy --strict app` (`18/18` files), Gateway `npm run build` (`tsc`), and Vitest `44/44` (`12/12` files) all pass**
- **Production Strategy Coupling:** None — `AdaptiveQuoter` and `AdvancedToxicityAnalyzer` remain unactivated in the live production strategy path ([engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py), [strategy.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy.py), [quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/quoter.py), [aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env), and [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json) are unchanged).

---

## 1. Files Modified & Created

### Modified Files
- [src/quant-engine/app/toxicity.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/toxicity.py) — Added bounded duplicate-`trade_id` idempotency to `ToxicityTracker` (matching TS `RegretTracker`) and implemented isolated Phase 3D `AdvancedToxicityAnalyzer`, `ToxicityAnalyzerConfig`, `FillContextObservation`, `MarketContextObservation`, `ToxicityEvidence`, `SymbolToxicityAnalysis`, `PortfolioToxicitySummary`, `LossClassification`, `ToxicityTelemetryStatus`, and `RecommendedToxicityAction`.
- [src/gateway/src/regret.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/regret.ts) — Added bounded duplicate-`trade_id` idempotency (`seenTradeIds` / `seenTradeOrder` up to `2,000` IDs + `getDuplicateFillCount()`) in exact parity with Python `ToxicityTracker`.
- [tests/unit/test_toxicity_parity.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/tests/unit/test_toxicity_parity.py) — Extended Python/TypeScript parity test to assert identical duplicate-fill rejection count (`1`) alongside `0/6` parallel-shift false positives and exact `toxicFillRate` parity.

### Created Files
- [tests/unit/test_toxicity_defense.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/tests/unit/test_toxicity_defense.py) — Deterministic unit suite testing random noise, transient reversion, label-free predator flow, parallel DV01 MTM losses (`2Y` vs `15Y`), volatility-driven losses, delayed markouts, missing/overdue/invalid telemetry, per-symbol isolation, duplicate fills, causal no-lookahead gates, recovery rollover, and deterministic replay.
- [docs/strategy/PHASE_3D_TOXICITY_DEFENSE_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_3D_TOXICITY_DEFENSE_REPORT.md) — This report.

---

## 2. Architecture & Detection/Response Separation

`AdvancedToxicityAnalyzer` operates cleanly as an independent analytical engine with bounded per-symbol memory:

1. **Causal Ingestion (`register_fill(FillContextObservation)`):** Rejects non-finite fills (`NaN`/`inf`/non-positive price or qty) fail-closed and ignores duplicate `trade_id` registrations via a bounded FIFO (`maxlen=2000`) + `set` in $O(1)$ time. Captures only execution-time observables (zero future prices, zero `CounterpartyType` dependency).
2. **Bounded Tick Settlement (`advance_with_tick(...)`):** Updates pending probes strictly when `elapsed = now_ms - fill_ts_ms >= 100`, `500`, `1000` ms. Settled history is capped per symbol (`deque(maxlen=120)`) ordered `(fill_ts_ms DESC, seq DESC, trade_id DESC)`.
3. **Separated Decision Output (`analyze_symbol()` / `analyze_portfolio()`):** Produces `toxicity_score`, `confidence`, `classification`, `telemetry_status`, explicit `ToxicityEvidence`, side-specific sizing/spread recommendations (`WIDEN_QUOTES`, `SELECTIVE_THROTTLE`, `PAUSE_OR_UNWIND`, `MONITOR_CAUTION`, `NONE`), and human-readable attributions without touching live execution.

---

## 3. Mathematical Formulation & Thresholds

- **Markout & DV01-Normalized Peer Expected Move (`compute_markout_bps`, `compute_dv01_normalized_expected_move_bps`):**
  - Raw markout (signed bps): $+\left(\frac{M_t - P_{\text{fill}}}{P_{\text{fill}}}\right)\cdot 10^4$ for `BUY`, reversed for `SELL`.
  - Peer parallel shift: $\Delta y_{\text{bps}} = \frac{\sum_{j \ne i} D_j (-r_j)}{\sum_{j \ne i} D_j^2}$, $E[r_i] = -D_i \Delta y_{\text{bps}}$ (`D_i = max(0.25, ModDur_i)`).
  - Excess markout: $\text{excess}_{500} = \text{markout}_{500} - \text{signed}(E[r_i])$.
- **Per-Instrument Volatility Normalization:**
  - Expected 500ms Brownian scale: $\sigma_{500, i} = \max\left(1.0,\; \sigma_{\text{annual}, i}\sqrt{\Delta t_{500\text{ms}}} \cdot 10^4\right)$ where $\Delta t_{500\text{ms}} = \frac{0.5 \times 60}{252 \times 6.5 \times 3600}$.
  - Volatility-standardized z-score: $z_{500} = \text{excess}_{500} / \sigma_{500, i}$.
  - Slow per-instrument baseline `ewma_base_vol_ratio` (`alpha = 0.04` on clipped inputs) computes normalized relative volatility `vol_normalized_ratio`.
- **Microstructure Corroboration & Classification (`ToxicityAnalyzerConfig`):**
  - **Normal Inventory / Macro MTM (`NORMAL_INVENTORY_MTM`):** $|\text{raw}_{500}| \ge 1.5$, $|E[r_i]| \ge 0.55 |\text{raw}_{500}|$, and $|\text{excess}_{500}| < 1.5\text{ bps}$.
  - **Random Noise (`RANDOM_NOISE`):** Transient reversion (`excess_1000 >= 0` after shallow `500ms` dip `< 3.0 bps`) or `excess_500 >= -1.125 bps`.
  - **Genuine Adverse Selection (`GENUINE_ADVERSE_SELECTION`):** Either $z_{500} \le -2.40$ persistent through `1000ms`, OR $z_{500} \le -1.25$ corroborated by at least one microstructure signal (`>= 0.35`) across post-fill path continuation (`+100 -> +500 -> +1000ms`), adverse order-book imbalance alignment, fill clustering (`cluster_window_ms = 1500ms`), observable predator evidence (`quote_age_ms >= 75ms`, adverse momentum), or liquidity deterioration.
  - **Volatility-Driven Loss (`VOLATILITY_DRIVEN_LOSS`):** Elevated relative volatility (`>= 1.65x`) with loss inside `[-2.40 sigma, -1.125 bps]` and without adverse microstructure corroboration.
  - **Insufficient / Degraded (`INSUFFICIENT_EVIDENCE`):** Fewer than `min_samples = 8` settled probes or invalid/overdue telemetry (`overdue > 1500ms`, orphan expiry `5000ms`), isolated strictly per symbol.

---

## 4. Causal Assumptions & Safeguards Verified

- Zero look-ahead bias: probes with `now_ms < fill_ts_ms + horizon_ms` never read future prices.
- Zero label dependence: `FillContextObservation` carries no `CounterpartyType` field.
- Bounded memory & duplicate safety: `seen_ids` (`<= 2,000` IDs/symbol), `settled` (`<= 120`/symbol), and `recent_fill_meta` (`<= 64`/symbol) prevent unbounded growth or duplicate-fill inflation.
- Missing/invalid telemetry fail-closed: `NaN`/non-finite feeds or `>= 4` overdue unsettled fills put only that symbol into `STALE_INVALID -> PAUSE_OR_UNWIND` without locking healthy peer instruments.

---

## 5. False-Positive Analysis (Baseline vs. Phase 3D Analyzer on `REGIMES_12` Seeds `1..5`)

Measured side-by-side over 5 paired seeds (`1..5`) across 6 simulated regimes using identical fills:

| Regime | Baseline `ToxicityTracker` Rate | Phase 3D `AdvancedToxicityAnalyzer` Rate | Settled Fills Breakdown (`adv` / `vol` / `noise`) |
|---|---:|---:|---|
| `calm` | `6.8%` | **`1.9%`** | `311` (`6` / `4` / `294`) |
| `noise_flow_only` | `10.5%` | **`2.7%`** | `240` (`7` / `2` / `221`) |
| `high_volatility` | `24.0%` | **`4.4%`** | `552` (`24` / `60` / `449`) |
| `predator_flow` | `15.0%` | `3.8%` | `895` (`34` / `21` / `805`) |
| `flash_crash` | `18.3%` | `9.3%` | `669` (`64` / `22` / `557`) |
| `combined_vol_predator` | `19.3%` | `4.8%` | `900` (`43` / `88` / `735`) |

- **False-positive reduction:** In `high_volatility`, false adverse classification drops sharply from `24.0%` to **`4.4%`** (`60` turbulent fills cleanly separated as `VOLATILITY_DRIVEN_LOSS`); in `noise_flow_only` (`0%` predator), toxic rate drops from `10.5%` to **`2.7%`**.

---

## 6. Unresolved Risks & Phase 3G Calibration Targets

1. **Predator Recall vs. `vol_annual` Inflation (`predator_flow` `3.8%`):** Because `MarketSimulator.ewma_var_annual` runs ~`2.7x` above `base_vol_annual` in normal/predator paths (documented in Phase 3C), dividing raw excess bps by raw `vol_annual`-derived `horizon_vol_500_bps` raises the noise denominator and lowers `predator_flow` recall unless `vol_z_adverse_threshold` and per-instrument baseline normalization are tuned together in **Phase 3G**.
2. **Gateway Integration Deferred:** Existing PostgreSQL / Redis gateway `RegretTracker` preserves exact Phase 1/2 calculation parity (`1.5 bps` threshold + bounded duplicate guard). Full multi-signal analyzer parameters are intentionally held isolated until Phase 3G controlled experiments establish precision/recall optimality.

---

## 7. Verification Suite Summary (Post-Final Edit)

- **Python `mypy --strict app` (`src/quant-engine`):** `Success: no issues found in 18 source files`
- **Python `pytest -c pyproject.toml -v` (`src/quant-engine`):** **`54 passed, 1 warning in 42.69s`** (`0` failed, `0` skipped — includes `test_toxicity_defense.py`, `test_toxicity_parity.py`, `test_adaptive_quoter.py`, `test_regime_detector.py`, and all Phase 1/2 suites)
- **Gateway `npm run build` (`src/gateway`):** `tsc --noEmit && tsc` passed (`0` errors)
- **Gateway `npx vitest run` (`src/gateway`):** **`12` test files passed, `44` tests passed in `17.90s`** (`0` failed, `0` skipped, including `test_p0_toxicity.ts` and `test_all_invariants.ts`)

---

## 8. Stage Gate

**Phase 3D is COMPLETE.** Production strategy execution remains unchanged and threshold tuning waits for Phase 3G. Awaiting explicit authorization before beginning **Phase 3E (Flash-Crash & Inventory Protection)** or **Phase 3G**.
