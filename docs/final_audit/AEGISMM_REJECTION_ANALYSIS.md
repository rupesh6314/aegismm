# AegisMM — System-Wide Rejection & Gate Behavior Analysis

- **Audit Date:** 2026-12-06
- **Scope:** Quantitative analysis of all `7` rejection and protective gating layers across Gateway, Quant Engine, Phase 3C–3F defense modules, Benchmark harnesses, and high-concurrency PostgreSQL load tests.

---

## 1. Execution Invariant Rejections (`invariants.ts` / `invariant_port.py`)

Both TypeScript ([invariants.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/invariants.ts)) and Python ([invariant_port.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/invariant_port.py)) share byte-identical config (`269c5e39177f2b3b...`) and pass `29/29` golden boundary vectors + `5`-seed E2E parity:

| Rejection Code | Trigger Condition | Audited Behavior |
|---|---|---|
| `INVALID_INPUT` | Non-finite (`NaN`/`Inf`), `<= 0` price/qty, negative `quote_age_ms`, invalid `side` | **VERIFIED FAIL-CLOSED** across both Python port (`TestClient`/unit) and TS `invariants.ts` (`test_p0_kill_switch_feedback.ts` `NaN`/`Inf` suite). |
| `UNKNOWN_INSTRUMENT` | Symbol absent from `instruments.json` (including SQLi / `UNKNOWN-99Y`) | **VERIFIED FAIL-CLOSED** (`test_instrument_registry.ts` `2/2` + Python port check in `task-2523`). |
| `KILL_SWITCH_ACTIVE` | `runHalted === true` (`engine_runs.halted`) | Blocks all fills post-halt (`18,007` blocked in `bench/results.json` `NaiveWithGuards` `extreme_crash`). |
| `CLOCK_SKEW_EXCEEDED` | `abs(observedSkewMs) > 250ms` (`gatewayNowMs - (quote_issued_ts_ms + quote_age_ms)`) | Evaluated **before** `STALE_QUOTE_TTL` (`test_clock_skew.ts` `1/1`). **DEFECT (`AUD-CRIT-06`):** Under DB lock queuing `>250ms`, triggers false rejections! |
| `STALE_QUOTE_TTL` | `quote_age_ms > 500ms` or `freeze_quotes === true` | Primary defense in latency attacks (`16,694` pre-commit rejections for `AegisMM` and `28,200` for `NaiveWithGuards` in [bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md#L116-L128)). |
| `MAX_INVENTORY_PER_ASSET` | `abs(projectedInv) > symbolMaxInv` (`100–250` units) | Verified (`test_race_condition.ts` `49/50` serialized rejections + Python port `10M` qty test). |
| `MAX_NOTIONAL_EXPOSURE` | Portfolio gross notional `> $55,000` (allows risk-reducing unwinds) | Verified (`test_race_condition.ts` cross-symbol write-skew check + Python port). |
| `FAT_FINGER_PRICE_BAND` | Price deviates `> 5%` (`price_pct`) or yield `> 50 bps` from reference/mid | Verified in `test_all_invariants.ts` (`16/16` unit vectors). |
| `MAX_TOXIC_FILL_RATE` | `rollingToxicFillRate >= 0.45` (`min_samples=8`), `telemetryStale`, or invalid telemetry on non-risk-reducing fill | Label-free enforcement (`PREDATOR`, `NOISE_FLOW`, `""`, unlabelled); `321` rejections in `bench/results.json`. Risk-reducing unwinds pass. |
| `MAX_DRAWDOWN_KILL_SWITCH` | Realized + unrealized drawdown `>= $1,500` (`15%` of `$10,000`) | Commits PG `engine_runs.status='LOCKED'`, writes `policy_outbox`, broadcasts kill event (`49` trips on `NaiveWithGuards` `extreme_crash`; `0/50` trips on `AegisMM`). |

---

## 2. Kill-Switch, Outbox Recovery & Lockout Behavior

- **Post-Commit Isolation:** Verified on PG 18.1 (`test_p0_kill_switch_feedback.ts` `6/6`) that SQL failure/rollback leaves `halted=false` and emits `0` feedback, while committed `LOCKED` states persist in `policy_outbox` across process crashes (`crash -> restart -> recoverLockedRun`).
- **Authorized Recovery Gate:** Clearing `MAX_DRAWDOWN_KILL_SWITCH` returns HTTP `409` without `authorize_reset: true`, and operator endpoints (`/api/kill-switch/toggle`, `/api/reset`, `/api/policy/config`, `/api/chaos`, `/api/shock`) fail closed (`403`) when `AEGIS_ADMIN_TOKEN` is unset or invalid.
- **Confirmed Defect Under CPU Saturation (`AUD-HIGH-05`):** In `task-2606`, `test_p0_kill_switch_feedback.ts` line `184` failed synchronous HTTP callback verification (`feedbackDelivered: false`) under CPU load due to the `300ms` HTTP delivery timeout.
- **Single-Step Gap-Risk Overshoot (`extreme_crash`):** Because drawdown kill switch evaluates realized + MTM post-step, holding open inventory into a `-1200 bps` instantaneous shock produces gap-risk overshoot beyond `$1,500` (`AS_NoDefense_KillSwitch` worst DD `$2,678.22` / `$1,178.08` overshoot in `bench/RESULTS.md#L149`).

---

## 3. Adaptive Quoter Rejections & Quote Withdrawals (Phase 3C — Isolated)

Verified via empirical probe (`task-2523` on `INFRA-15Y`, plus `test_adaptive_quoter.py` `16/16`):

| Regime / Input | Action Emitted | Spread / Size Effect |
|---|---|---|
| `CALM` (complete telemetry) | `COMPETITIVE` | `0.88x` spread, `1.15x` size (respecting `1.5 bps` fee edge floor) |
| `NORMAL` / `regime_decision=None` | `STANDARD` | `1.00x` (`>=1.20x` spread, `<=0.80x` size if missing/stale telemetry) |
| `PREDATOR_FLOW` / `HIGH_VOLATILITY` / `TOXIC_FLOW` | `DEFENSIVE` / `SELECTIVE_WITHDRAW` | `1.50x–2.20x+` spread; `0.35x–0.50x` size; pulls vulnerable imbalanced side (`0`) |
| `PRICE_JUMP` / `FLASH_CRASH` / `EXTREME_CRASH` | `WITHDRAWN` (flat) / `RISK_REDUCTION` (inv!=0) | Verified on `INFRA-15Y` `long 60`: emits `bid_size=0, ask_size=4` (unwind-only) |
| `DATA_STALE`, `age > 500ms`, `skew > 250ms`, `NaN`/`Inf`, `dd >= 15%` | `REJECTED` (`quote=None`) | Fail-closed quote cancellation & recovery hysteresis cooldown armed |

---

## 4. Toxicity Analysis & Blockouts (Phase 1.6 Live vs. Phase 3D Isolated)

- **Live Phase 1.6 (`ToxicityTracker` / `RegretTracker`):**
  - Blocks non-risk-reducing fills when settled peer-adjusted toxic rate `>= 45%` (`minSamples=8`, window `30` ordered strictly `fillTsMs DESC`).
  - Orphaned unsettled probes expire after `1500ms` overdue (scoped per symbol with `5000ms` garbage collection), eliminating Phase 1.5's global deadlock (`P15-P1-005`).
- **Isolated Phase 3D (`AdvancedToxicityAnalyzer`, 12 regimes × 5 seeds, `task-2609`):**
  - **False-positive suppression verified:** On `calm` (`232` fills, `211` settled), only `3` (`1.42%`) flagged `GENUINE_ADVERSE_SELECTION` while `202` (`95.7%`) classified as `RANDOM_NOISE`, `2` as `VOLATILITY_DRIVEN_LOSS`, `4` as `NORMAL_INVENTORY_MTM`. On `noise_flow_only` (`251` fills, `232` settled): `7` (`3.02%`) adverse, `212` `RANDOM_NOISE`.
  - **Turbulence separation verified:** On `high_volatility` (`272` fills, `248` settled), `35` separated cleanly as `VOLATILITY_DRIVEN_LOSS` and `18` as `GENUINE_ADVERSE_SELECTION`.
  - **Recall gap (`AUD-HIGH-03`):** On `predator_flow` (`274` fills, `249` settled), raw `vol_annual` inflates `sigma_500`, suppressing `GENUINE_ADVERSE_SELECTION` flags to `6` (`2.4%`) vs `211` `RANDOM_NOISE` unless calibrated in `Phase 3G`.

---

## 5. Flash-Crash & Inventory Protection Rejections (Phase 3E — Isolated)

Measured via paired 20-seed comparison (`task-2609`):

- **`flash_crash` (`20` seeds):** `CrashAndInventoryProtector` blocked **`310`** risk-increasing fills while permitting **`384`** risk-reducing unwinds (`fills/ep` dropped `68.8 -> 42.0`, Peak Portfolio Inv `39.2 -> 33.8`, Mean Max DD `$27.30 -> $26.32`, Mean PnL `+$8.46 -> +$11.00`).
- **`extreme_crash` (`20` seeds):** Blocked **`491`** risk-increasing fills while preserving **`402`** unwinds (`fills/ep` `103.8 -> 42.8`, Peak Inv `32.2 -> 25.5`, **Mean Max DD cut 55.4% from `$94.31` to `$42.07`**; Mean PnL `+$23.35 -> +$17.12` because blocking eliminated speculative OU bounce exposure).
- **`AUD-HIGH-04` sensitivity:** `PHASE_3E` report confirms `sudden_price_jumps` (`+/-300 bps`) restricts `50.0%` of post-shock observations because `persistent_move_bps_low = 110 bps`.

---

## 6. Latency, Stale Data & Clock-Skew Rejections (Phase 3F — Isolated)

Measured via `LatencyExecutionMonitor` sweep (`task-2609`):

| Simulated Delay / Anomaly | Health State | Recommendation | Quote Safe / Allow New | TTL / Spread Mult | Reason Code |
|---|---|---|---|---|---|
| `0 ms` | `HEALTHY` | `NORMAL_QUOTING` | `True` / `True` | `500.0 ms` / `1.00x` | `LATENCY_HEALTHY` |
| `100 ms` | `DEGRADED` | `SHORTEN_QUOTE_VALIDITY` | `True` / `True` | `398.0 ms` / `1.25x` | `DEGRADED_P95_E2E=202MS` |
| `250 ms` | `HIGH_LATENCY` | `WIDEN_QUOTES` | `True` / `True` | `200.0 ms` / `1.65x` | `HIGH_P95_LATENCY_E2E=502MS_ACK=252MS` |
| `500 ms` (`AUD-MED-03`) | `HIGH_LATENCY` | `WIDEN_QUOTES` | `True` / `True` | `200.0 ms` / `1.65x` | `HIGH_P95_LATENCY_E2E=1002MS_ACK=502MS` |
| `600 ms` | `STALE_DATA` | `WITHDRAW_QUOTES` | `False` / `False` | `0.0 ms` / `2.80x` | `STALE_MD_AGE_600MS` |
| `1000 ms` | `STALE_DATA` | `WITHDRAW_QUOTES` | `False` / `False` | `0.0 ms` / `2.80x` | `STALE_MD_AGE_1000MS` |
| `+400 ms` forward skew | `CLOCK_UNCERTAIN` | `WITHDRAW_QUOTES` | `False` / `False` | `0.0 ms` / withdraw | `CLOCK_SKEW_+400MS` |
| Cancel-then-fill race | Terminal `FILLED` | State preserved | `Late CANCEL_ACK rejected` | — | `LATE_EVENT_AFTER_TERMINAL_FILLED` |

---

## 7. High-Concurrency & Queue Contention Rejections (`c=1` to `c=100`, Live PostgreSQL 18.1)

Measured cleanly in `task-2537` (`audit_pg18_concurrency.mjs`, real PostgreSQL 18.1 `port 55436`, plus `bench/results.json` cross-verification):

| Workload | Attempted | Accepted | Rejected | `CLOCK_SKEW_EXCEEDED` | `MAX_TOXIC_FILL_RATE` | Errors / Deadlocks | p50 / p99 Latency |
|---|---:|---:|---:|---:|---:|---:|---|
| `diff6_c1` (6 sym, c=1) | 300 | 175 | 125 | **0** | 125 | 0 / 0 | `6.57ms` / `11.07ms` |
| `diff6_c10` (6 sym, c=10) | 500 | 273 | 227 | **0** | 227 | 0 / 0 | `41.37ms` / `107.46ms` |
| `diff6_c25` (6 sym, c=25) | 600 | 208 | 392 | **22** | 389 | 0 / 0 | `96.01ms` / `351.83ms` |
| `diff6_c50` (6 sym, c=50) | 800 | 117 | 683 | **342** | 616 | 0 / 0 | `217.39ms` / `791.15ms` |
| `diff6_c100` (6 sym, c=100) | 800 | 61 | 739 | **414** | 577 | 0 / 0 | `302.36ms` / `1777.85ms` |
| `same1_c50` (1 sym, c=50) | 600 | 11 | 589 | **579** | 406 | 0 / 0 | `276.21ms` / `708.71ms` |

*(Note: Multiple invariant rule codes can apply simultaneously per rejected fill, so `reasonCounts` sums exceed `rejected` fill counts. Furthermore, in [bench/results.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/results.json) where toxicity was disabled/not breached, `same_asset_50way` still rejected `1,160 / 2,000` (`58.0%`) and `diff_asset_50way` rejected `1,749 / 2,000` (`87.45%`) due solely to `CLOCK_SKEW_EXCEEDED` queue starvation.)*

**Root Cause Confirmation (`AUD-CRIT-06`):** Zero SQL deadlocks or errors occur across `3,600` concurrent live PG transactions, proving database locking safety, **but** sampling `gatewayNowMs` *inside* `executeLockedFillTransaction()` rather than upon request arrival turns lock wait time `>250ms` into false `CLOCK_SKEW_EXCEEDED` rejections whenever concurrency reaches `>=25`.
