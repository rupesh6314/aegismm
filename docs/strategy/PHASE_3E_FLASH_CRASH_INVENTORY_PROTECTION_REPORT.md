# AegisMM — Phase 3E Flash-Crash & Inventory Protection Report

- **Date:** 2026-12-06
- **Stage:** Phase 3E — Flash-Crash & Inventory/DV01 Protection (Strictly Isolated)
- **Status:** **COMPLETE — Python pytest `62/62`, `mypy --strict app` (`19/19` files), Gateway `npm run build` (`tsc`), and Vitest `44/44` (`12/12` files) all pass**
- **Configuration Hash (`load_quant_config().config_hash`):** `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`

---

## 1. Deliverables & Isolation Confirmation

### New Files Created
- [src/quant-engine/app/crash_protection.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/crash_protection.py) — Isolated `CrashAndInventoryProtector`, `CrashProtectionConfig`, `DefensiveAction`, `CrashObservationInput`, `SymbolProtectionDecision`, `PortfolioProtectionDecision`, `OrderIntent`, and `OrderProtectionVerdict`.
- [tests/unit/test_crash_protection.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/tests/unit/test_crash_protection.py) — Unit tests covering flash crashes, extreme crashes, temporary jumps vs persistent crashes, liquidity disappearance, single-instrument vs systemic stress, long/short inventory, DV01 concentration (`2Y` vs `15Y`), risk-reducing vs risk-increasing order gating, stale/non-finite telemetry fail-closed checks, recovery hysteresis, and deterministic replay.
- [docs/strategy/PHASE_3E_FLASH_CRASH_INVENTORY_PROTECTION_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_3E_FLASH_CRASH_INVENTORY_PROTECTION_REPORT.md) — This report.

### Unmodified Baseline, Live Execution, and Phase 3A–3D Checksums
Verified via SHA-256 that Phase 2 baseline files, configuration, live execution loop, and Phases 3A–3D modules remain completely untouched:

| Artifact / File | Status | SHA-256 Checksum |
|---|---|---|
| [aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env) | Unmodified | `c4f0e31dc5ef6e7df474c36c2c109dc50249d1f2247ff31561dddac142757c5c` |
| [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json) | Unmodified | `39df89a8747b13d44115d1653764b98f42ddb1fa92ecabbf36dad81bfe9bbb45` |
| [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json) | Unmodified | `7af60159b55cc7cdb4893a3038a70ac3e859d68aa5edfe6def5db8088f5ea59a` |
| [src/quant-engine/app/quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/quoter.py) | Unmodified | `8d586882cd211634707eb3dc75fe3ca93043b97e55329df24abd79428efbe92a` |
| [src/quant-engine/app/strategy.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy.py) | Unmodified | `f116aa1fa049d6fcdea2f4894af1b8b081d93b62a4f13d4d93adf9d611d6f53f` |
| [src/quant-engine/app/engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py) | Unmodified | `47cfd38b25a5f35529aa3393255ddb8dc21dd77803d641e15b2aa75326881932` |
| [src/quant-engine/app/regime_detector.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/regime_detector.py) | Unmodified | `55c3d93c4fb156a800be994e4f7c3f42f48ba3b1635a5a4d4e1437beb7ff4e2e` |
| [src/quant-engine/app/adaptive_quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/adaptive_quoter.py) | Unmodified | `1bc2c5badec3c080036c3f81b1987122e597127e27cc3cc09df599092edb71e3` |
| [src/quant-engine/app/toxicity.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/toxicity.py) | Unmodified | `58d29601a0646bb08794816fcec2ca544bc9761e4db6a518f2c13d6977defd7c` |

---

## 2. State Machine & Transition Specification (`DefensiveAction`)

| State (Severity) | Escalation Entry Conditions (Immediate) | Risk-Increasing | Risk-Reducing | Recovery / Step-Down Rule (`downgrade_hysteresis = 0.12`) |
|---|---|---|---|---|
| `NORMAL` (`0`) | Healthy baseline; `freshness_ok=True`; low stress/utilization | Allowed (`1.0x`) | Allowed (`1.0x`) | Default healthy state |
| `WIDEN_QUOTES` (`1`) | `vol_acc_s >= 0.25`, `spread_s >= 0.25`, or `age > 300ms` | Allowed (`0.85x`) | Allowed (`1.0x`) | Min dwell `2`, stab `3` (`stress <= 0.10`) -> `NORMAL` |
| `REDUCE_QUOTE_SIZE` (`2`) | Temporary isolated jump (`is_temp_jump`), `liq_stress >= 0.40`, or `inv/dv01 >= 0.55` | Allowed (`0.45x`) | Allowed (`1.0x`) | Min dwell `2`, stab `3` (`stress <= 0.16`) -> lower state |
| `WITHDRAW_RISK_INCREASING_QUOTES` (`3`) | `inv >= 85%`, `dv01 >= 88%`, or severe liquidity depletion (`>= 0.65`) + shock | **Blocked (`0.0x`)** | **Allowed (`1.25x`)** | Min dwell `3`, stab `3` (`stress <= 0.23`) -> steps down via `WIDEN_QUOTES` |
| `RISK_REDUCTION_ONLY` (`4`) | Multi-signal persistent crash (`>= 2` signals: cascade + vol/liq/imbalance/wrong-way inv) | **Blocked (`0.0x`)** | **Preserved (`1.25x`)** | Min dwell `4`, stab `5` (`stress <= 0.28`) -> steps down to `REDUCE_QUOTE_SIZE` first |
| `EMERGENCY_HALT` (`5`) | Extreme crash (`>= 450–1000 bps`), systemic multi-bond crash, drawdown `>= 15%`, or stale/non-finite telemetry | **Blocked (`0.0x`)** | Finite fresh: `0.75x`; **Stale/Non-finite: `0.0x`** | Min dwell `5`, stab `5` (`freshness_ok` + non-systemic + `stress <= 0.33`) -> steps to `REDUCE_QUOTE_SIZE` |

### Temporary Jump vs. Persistent Flash Crash
- Isolated single-tick jumps (`same_dir_run <= 1`) that partially revert (`reversion_relief_ratio >= 0.30`) without sustained liquidity collapse enter `REDUCE_QUOTE_SIZE` (`TEMP_JUMP_WATCH`) while preserving two-sided quoting capability.
- Multi-tick same-direction cascades (`same_dir_run >= 2` + `window_move_bps >= 110 bps`) corroborated by `>= 2` independent stress signals (`cascade`, `vol_accel`, `liq_stress`, `imbalance`, or `wrong_way_exposure`) escalate immediately to `RISK_REDUCTION_ONLY` / `EMERGENCY_HALT`.

---

## 3. Fixed-Income DV01 Concentration & Risk-Reducing Order Gate

- **Bond Duration Weighting:** Calls `compute_bond_risk_metrics(spec, mid, inventory)` directly so `INFRA-15Y` (`unit_dv01 ~ $0.089/bp`) hits `symbol_dv01_budget = $5.0/bp` at ~`56` units, whereas short-duration `GOVT-2Y` (`unit_dv01 ~ $0.018/bp`) can carry much larger nominal units within the same duration budget.
- **Portfolio Concentration & Systemic Isolation:** Tracks `portfolio_gross_notional`, `portfolio_net_dv01`, `portfolio_gross_dv01`, and DV01 Herfindahl index (`dv01_hhi`). A crash on 1 low-DV01 bond remains isolated (`systemic_crash_active = False`); escalating to portfolio-wide `RISK_REDUCTION_ONLY` / `EMERGENCY_HALT` requires either `>= 2` crashing bonds, `>= 2` stale bonds (or majority), or `>= 35%` share of a material (`>= 20%` of `portfolio_dv01_budget`) portfolio DV01 book crashing simultaneously.
- **Explicit Order Gate (`evaluate_proposed_order`):**
  - Strictly separates `is_risk_reducing` (`abs(post_inventory) < abs(current_inventory)`) from `is_risk_increasing` (`abs(post_inventory) >= abs(current_inventory)`).
  - Enforces hard `max_inventory`, `max_notional_exposure = $55,000`, `max_drawdown_pct = 0.15`, and stale/non-finite fail-closed checks on all risk-increasing orders, while preserving bounded risk-reducing unwinds whenever market pricing is finite and fresh.

---

## 4. Measurable Before/After Protection Evidence (`REGIMES_12`, 20 Paired Seeds `1..20`)

Evaluated `CrashAndInventoryProtector` across all `6` bonds over `20` paired seeds (`12,000` symbol-tick observations per regime; production strategy untouched):

| Regime | Baseline Phase 2 Max DD / Inv Crash Note | Phase 3E Risk-Increase Restricted % | Triggered Crash Seeds (`out of 20`) | Detection Lag After First Shock Tick |
|---|---:|---:|---:|---:|
| `calm` | `$3.05` DD (healthy normal trading) | **`0.0%`** | `0 / 20` | `N/A` (zero false trips) |
| `sudden_price_jumps` (`+/-300 bps`) | `$48.36` DD, `-$8.25` inv drift | `50.0%` | `20 / 20` | **`1.00 tick`** (`100ms`) |
| `flash_crash` (`-350/-250 bps`) | `$32.69` DD, `-$11.26` inv crash loss | `47.5%` | `20 / 20` | **`1.00 tick`** (`100ms`) |
| `extreme_crash` (`-1200/-1200/-1000 bps`) | `$15.96` DD, `56.1%` toxic rate | `63.0%` | `20 / 20` | **`1.00 tick`** (`100ms`) |

---

## 5. Threshold Rationale & Unresolved Risks

- **Thresholds:** Window (`20` ticks = `2s`), `persistent_move_bps_low = 110 bps`, `extreme_move_bps_low = 450 bps`, `vol_accel_warn = 1.45`, `max_quote_age_ms = 500ms`, `max_notional_exposure = $55,000`, `max_drawdown_pct = 0.15`, and `crash_recovery_confirm_ticks = 5` ensure zero false restrictions during `calm` paths while capturing flash shocks within `1` tick (`100ms`).
- **Unresolved Risk (`sudden_price_jumps` 300 bps sensitivity):** In `REGIMES_12`, synthetic shocks of `+/-300 bps` cross `persistent_move_bps_low = 110 bps`, triggering risk-reduction restrictions (`50.0%` post-shock window). While protective against the `$48.36` Phase 2 drawdown in `sudden_price_jumps`, optimal distinction between reversible `300 bps` shocks vs irreversible crashes belongs to coupled PnL-vs-drawdown evaluation in **Phase 3G** once full strategy wiring is authorized.

---

## 6. Verification Suite Summary (Post-Final Edit)

- **Python `mypy --strict app` (`src/quant-engine`):** `Success: no issues found in 19 source files`
- **Python Phase 3E Suite (`pytest -c pyproject.toml ../../tests/unit/test_crash_protection.py -v`):** **`8 passed in 0.30s`**
- **Full Python Suite (`pytest -c pyproject.toml -v` in `src/quant-engine`):** **`62 passed, 1 warning in 64.98s`** (`0` failed, `0` skipped)
- **Gateway `npm run build` (`src/gateway`):** `tsc --noEmit && tsc` passed (`0` errors)
- **Gateway `npx vitest run` (`src/gateway`):** **`12` test files passed, `44` tests passed in `43.22s`** (`0` failed, `0` skipped)

---

## 7. Stage Gate

**Phase 3E is COMPLETE.** Stopping here per instructions — awaiting explicit authorization before beginning **Phase 3F (Latency Awareness)** or **Phase 3G**.
