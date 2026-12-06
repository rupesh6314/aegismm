# AegisMM — Phase 1 Critical Safety & Execution Remediation Report

- **Phase:** Phase 1 — Critical Safety & Execution Remediation
- **Date:** 2026-12-05
- **Git / Repo State:** `NO_GIT_REPO` (no `.git` initialized automatically; all pre-existing files and changes preserved).
- **Config Provenance (`aegis.env` + `instruments.json`):** Synced SHA-256 `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b` preserved unchanged (zero parameter edits, zero schema/migration edits, zero dependency additions).

---

## 1. Executive Summary

Phase 1 remediated the confirmed execution-safety, toxicity-invariant, and test-harness defects identified in Phase 0 (`AEGIS-P0-001`, `AEGIS-P0-002`, and `AEGIS-P1-001`), verified full **Python/TypeScript parity (`29` golden vectors + `5`-seed x `2`-regime E2E gateway replay)**, and passed **`17/17` pytest**, **`15/15` `mypy --strict`**, **`40/40` Vitest (PGlite)**, and **`40/40` Vitest (live PostgreSQL 18.1, `AEGIS_TEST_INFRA=real`)**.

`AEGIS-P0-003` (live **Redis Streams `XAUTOCLAIM`/DLQ** and **Docker Compose `< 3 min` cold-boot**) remains **`BLOCKED`** on this Windows host because `docker`, `make`, and `redis-server` are absent; a complete 10-step reproducible verification procedure is documented below.

---

## 2. AEGIS-P0-001 Root Cause & Correction

### Root Cause
1. When an external `POST /api/trades` call triggered `MAX_DRAWDOWN_KILL_SWITCH` inside `submitFillAtomic()`, PostgreSQL updated `engine_runs.status = 'LOCKED'`, **but** `submitFillAtomic()` updated `this.halted = true` without calling `sendPolicyFeedback()`. Python Quant Core remained un-notified until the next `processTickEnvelope()` feedback cycle (up to `10` ticks / `~1s`).
2. `checkMarkToMarketDrawdown()` mutated `this.halted = true` / `this.dbLocked = true` *before* committing the PostgreSQL transaction (`db.withTransaction`), violating transactional state isolation on SQL rollback.
3. `sendPolicyFeedback()` previously fired Redis `XADD` with `.catch(() => {})` and ignored WebSocket disconnection or HTTP fallback failure, returning `void` with zero retry or failure visibility.
4. `POST /api/kill-switch/toggle` could clear a crash-induced `MAX_DRAWDOWN_KILL_SWITCH` lock with `{ halted: false }` without requiring explicit reset authorization.

### Correction Implemented ([gateway.ts](../../src/gateway/src/gateway.ts), [types.ts](../../src/gateway/src/types.ts))
1. **Strict Post-Commit State & Immediate Dispatch:** Both `submitFillAtomic()` and `checkMarkToMarketDrawdown()` apply `this.halted = true`, `this.dbLocked = true`, `this.haltReason`, WS `TICK_UPDATE` broadcast, and immediate `await sendPolicyFeedback(..., { syncHttpFallback: true, forceHttpRetry: true })` **strictly after** PostgreSQL transaction commit succeeds (zero side effects if DB rolls back).
2. **Multi-Channel Feedback + Failure Visibility + Retry:** `sendPolicyFeedback()` returns `Promise<boolean>`, accumulates unacknowledged `rejected_trade_ids`, attempts WebSocket (`/ws/stream`), awaited Redis `XADD` (`aegis:stream:policy`), and bounded-timeout HTTP fallback (`POST /api/policy`, `300ms` timeout, coalesced within `500ms` unless `forceHttpRetry=true`). If all channels fail, it logs an explicit error, sets `policyFeedbackPendingRetry = true` + `lastFeedbackDeliveryError` (surfaced via `/api/health`, `getFeedbackDeliveryState()`, and `CommitFillResult.feedbackDelivered`), and retries automatically on subsequent ticks/requests.
3. **Authorized Recovery Enforcement:** `POST /api/kill-switch/toggle` returns HTTP `409` if `haltReason === 'MAX_DRAWDOWN_KILL_SWITCH'` unless explicitly cleared via `POST /api/reset` or `authorize_reset: true`, and both endpoints enforce `AEGIS_ADMIN_TOKEN` (`403`) when configured.

---

## 3. AEGIS-P0-002 Root Cause & Correction

### Root Cause
`InvariantValidator.evaluateFill()` (`invariants.ts#L302`) and `evaluate_fill_python_port()` (`invariant_port.py#L208`) gated `MAX_TOXIC_FILL_RATE` trade rejection on `fill.counterparty_type === 'PREDATOR'`. Unlabelled or spoofed external tournament fills (`'NOISE_FLOW'`, `""`, or `undefined`) completely bypassed the critical toxicity gate (`>= 45%`), and missing/stalled markout telemetry failed open (`settledSampleCount === 0` skipped the rule).

### Correction Implemented ([invariants.ts](../../src/gateway/src/invariants.ts), [invariant_port.py](../../src/quant-engine/app/invariant_port.py), [regret.ts](../../src/gateway/src/regret.ts))
1. **Removed Simulator-Label Gate:** Under critical toxicity (`rollingToxicFillRate >= maxToxicFillRate`, default `0.45`, with `>= toxicMinSamples`), BOTH TypeScript and Python widen spreads to `critSpreadMult` (`2.6x`) and block **any non-risk-reducing fill (`!isRiskReducing`)** regardless of `counterparty_type`, while continuing to allow risk-reducing unwinds (`Math.abs(projectedInv) < Math.abs(existingPos.inventory)`).
2. **Fail-Closed Stale/Missing Telemetry Protection:** Non-finite or negative `rollingToxicFillRate` / `settledSampleCount`, rate `> 1`, or `telemetryStale === true` (detected by `RegretTracker.getRollingMetrics(30, nowMs, minSamples)` when unsettled fills exceed `1500ms` past fill time without mid observations) forces `critSpreadMult` and blocks non-risk-reducing fills (`MAX_TOXIC_FILL_RATE`) rather than failing open at `0%`.
3. **Market-Normalized & Noise-Filtered Classification:** See Section 4.

---

## 4. Updated Toxicity Methodology

- **Preserved Horizons & Policy Constants:** Retains `+100ms`, `+500ms`, and `+1000ms` signed markout tracking (`computeMarkoutBps`), rolling window `30`, `toxicMinSamples = 8`, `toxicMarkoutThresholdBps = 1.5 bps`, `warnToxicFillRate = 0.25` (`1.65x`), and `maxToxicFillRate = 0.45` (`2.6x`).
- **Broad Market-Wide Move Adjustment (`RegretTracker`):** Captures peer instrument mids at fill registration (`baselinePeerMids`). At `+500ms` and `+1000ms`, computes equal-weighted peer basket return `peerMoveBps` across instruments `sym !== fill.symbol` and derives **idiosyncratic excess markout**:
  - `excessMarkoutBps = rawMarkoutBps - signedPeerMoveBps` (or `rawMarkoutBps` when no peers exist).
  - Parallel cross-market movements affect all instruments similarly (`excessMarkoutBps ≈ 0`) and are **not** misclassified as adverse-selection sniping, whereas single-instrument adverse price jumps after fill trigger `excess500Bps < -1.5 bps`.
- **Transient Noise Filtering at `+1000ms`:** If a modest `+500ms` adverse move (`> -2 * threshold`) fully mean-reverts positive by `+1000ms` (`excess1000Bps >= 0`), settlement clears transient noise (`isToxic = false`). Persistent adverse moves remain flagged until evicted by rolling window turnover (`30` settled fills).
- **Unsettled & Delayed Markouts:** Delayed mid ticks settling cleanly before timeout classify normally when received; fills missing mid updates beyond `1500ms` increment `overdueUnsettledCount` and raise `telemetryStale` fail-closed.

---

## 5. Python / TypeScript Parity Results

- Regenerated TypeScript reference fixture ([gateway_golden_vectors.json](../../tests/fixtures/gateway_golden_vectors.json)) via `node scripts/export_golden_vectors.mjs`: **`29` boundary/scenario golden vectors** (`CONFIG_HASH = 269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`), adding `toxic_crit_noise_reject`, `toxic_crit_unlabelled_reject`, `toxic_crit_risk_reducing_pass`, and `toxic_stale_telemetry_reject`.
- Executed `tests/unit/test_gateway_parity.py` (all post-final-edit):
  - `test_python_port_matches_all_typescript_golden_vectors`: **PASSED** (`29/29` exact matches on `allowed`, `ruleCodes`, `triggerKillSwitch`, `adaptiveSpreadMult`).
  - `test_python_port_parity_mutation_threshold_detects_mismatch`: **PASSED** (`maxQuoteAgeMs: 499` mutation fails parity as expected).
  - `test_e2e_5_seeds_x_2_regimes_match_real_typescript_gateway`: **PASSED** (`seeds 1001..1005` x `jump_flash_crash`, `latency_attack`, `verify_parity_e2e.mjs` -> `0` mismatches).
  - `test_max_toxic_fill_rate_is_label_free_and_matches_ts_gateway`: **PASSED** (`PREDATOR`, `NOISE_FLOW`, `""`, unwind, and `telemetry_stale=True` match TS Gateway).

---

## 6. AEGIS-P1-001 Correction

- **Root Cause:** Passing `../../tests/unit ../../tests/chaos` to `pytest` from `src/quant-engine` shifts pytest's inferred `rootdir` to `<repo_root>`, causing `src/quant-engine/pyproject.toml` (`pythonpath = ["."]`) to be ignored and raising `ModuleNotFoundError: No module named 'app'` across all `5` Python test files.
- **Fix:** Updated [Makefile](../../Makefile#L36-L38) (`mypy --strict app && pytest -c pyproject.toml -v`) and [.github/workflows/ci.yml](../../.github/workflows/ci.yml#L59-L63) (`mypy --strict app` and `pytest -c pyproject.toml -v`) so `src/quant-engine/pyproject.toml` is the single canonical pytest configuration across Windows, Linux CI, and `.venv`.

---

## 7. P0-003 Infrastructure Verification Plan & Status (`BLOCKED` Locally)

### Local Execution Status
- **Docker / `make run` / `make demo`:** **`BLOCKED`** — `docker` and `make` binaries are not installed on this Windows host.
- **Real Redis (`XAUTOCLAIM` / DLQ):** **`BLOCKED`** — `redis-server` binary is not installed locally. During `AEGIS_TEST_INFRA=real` execution on Windows PostgreSQL 18.1, `test_idempotency.ts (b)` automatically exercised `SimulatedRedisStream` (NOT real Redis).

### Reproducible 10-Step Verification Runbook (Run on Linux / Docker Desktop / CI)
1. **Docker Compose Cold Boot (`<= 180s`):** `time make run` (or `make demo`), verify `postgres:16.6-alpine` (`pg_isready`), `redis:7.4.1-alpine` (`redis-cli ping`), `quant-engine:8001` (`/health`), `gateway:8090` (`/api/health`), and `dashboard:5173` reach healthy state `< 180s`.
2. **Redis Cold Start:** `redis-cli ping` -> `PONG`; confirm gateway `redisStreamActive === true` on `/api/snapshot`.
3. **Consumer Group Creation:** Inspect `XINFO GROUPS aegis:stream:ticks` (`gateway-ticks-group`) and `XINFO GROUPS aegis:stream:policy` (`quant-policy-group`).
4. **Message Delivery:** Confirm `XLEN aegis:stream:ticks` advances and `/api/snapshot` `seq` increments continuously without drops.
5. **Consumer Crash Simulation:** Execute `AEGIS_TEST_INFRA=real REDIS_URL=redis://127.0.0.1:6379 npm test` inside `src/gateway`; specifically verify `test_idempotency.ts (b)` kills `c1` after Postgres commit and before `XACK`.
6. **Pending Message Recovery (`XPENDING`):** Inspect `XPENDING aegis:stream:ticks gateway-ticks-group` showing `1` un-acked pending entry owned by `consumer-crashed-1`.
7. **`XAUTOCLAIM`:** After `minIdleMs`, verify recovery consumer reclaims via real Redis `XAUTOCLAIM`, deduplicates in `order_verdicts`, executes `XACK`, and returns `XPENDING == 0` with `trades` count `1`.
8. **Dead-Letter Handling (DLQ):** Exceed `maxDeliveries` (`3`) on poison envelope and inspect `XRANGE aegis:stream:ticks:dlq - +` (`reason = MAX_DELIVERIES_EXCEEDED`) plus `XACK` cleanup.
9. **Redis Disconnection:** `docker compose pause redis` during live traffic -> verify gateway stops cleanly or switches safely without committing unvalidated trades, and `/api/health` surfaces feedback retry status if halt occurs while disconnected.
10. **WebSocket Fallback:** Stop/omit Redis (`REDIS_URL=""`) -> confirm `quant-engine` `/ws/stream` + HTTP `/api/policy` deliver `TICK_BUNDLE` and immediate `POLICY_FEEDBACK` end-to-end (`node scripts/demo.mjs`).

---

## 8. Files Modified

- [src/gateway/src/types.ts](../../src/gateway/src/types.ts)
- [src/gateway/src/regret.ts](../../src/gateway/src/regret.ts)
- [src/gateway/src/invariants.ts](../../src/gateway/src/invariants.ts)
- [src/gateway/src/gateway.ts](../../src/gateway/src/gateway.ts)
- [src/quant-engine/app/invariant_port.py](../../src/quant-engine/app/invariant_port.py)
- [Makefile](../../Makefile)
- [.github/workflows/ci.yml](../../.github/workflows/ci.yml)
- [scripts/export_golden_vectors.mjs](../../scripts/export_golden_vectors.mjs)
- [tests/fixtures/gateway_golden_vectors.json](../../tests/fixtures/gateway_golden_vectors.json)
- [tests/unit/test_gateway_parity.py](../../tests/unit/test_gateway_parity.py)
- [tests/invariants/test_p0_kill_switch_feedback.ts](../../tests/invariants/test_p0_kill_switch_feedback.ts) *(new)*
- [tests/invariants/test_p0_toxicity.ts](../../tests/invariants/test_p0_toxicity.ts) *(new)*
- [docs/audit/PHASE_0_BASELINE_REPORT.md](PHASE_0_BASELINE_REPORT.md) *(Defect Register updated)*

---

## 9. Tests Added

1. **[tests/invariants/test_p0_kill_switch_feedback.ts](../../tests/invariants/test_p0_kill_switch_feedback.ts)** (`4` tests):
   - External `POST /api/trades` triggering `MAX_DRAWDOWN_KILL_SWITCH` immediately delivers WS `POLICY_FEEDBACK`, handles duplicate replay (`deduplicated=true`), and rejects `15` concurrent in-halt `POST /api/trades` calls fail-closed (`KILL_SWITCH_ACTIVE`).
   - HTTP `/api/policy` fallback delivery when WS is down, and non-silent failure reporting (`feedbackDelivered: false`, `pendingRetry: true`, `failures >= 1`) when all channels fail.
   - Authorized reset checks (`403` without `AEGIS_ADMIN_TOKEN`, `409` on bare toggle unlock under `MAX_DRAWDOWN_KILL_SWITCH`, `200` on explicit `POST /api/reset`).
   - Database transaction rollback safety (`FORCED_TX_ROLLBACK` keeps `halted=false` and `attempts=0` feedback).
2. **[tests/invariants/test_p0_toxicity.ts](../../tests/invariants/test_p0_toxicity.ts)** (`3` tests):
   - Label-free blocking across `'PREDATOR'`, `'NOISE_FLOW'`, `'UNKNOWN_BOT'`, and `undefined` under critical rolling toxicity (`>= 45%`), while passing ordinary `NOISE_FLOW` under normal rates.
   - Fail-closed rejection on `telemetryStale=true` and `NaN` rolling rate.
   - End-to-end `RegretTracker` + PostgreSQL proof covering profitable fills, broad market-wide `-10 bps` drop (not flagged toxic), `+500ms`/`+1000ms` transient bounce noise suppression, delayed `800ms` markouts, missing markout past `1500ms` (`overdueUnsettledCount=1`, `telemetryStale=true`), rolling breach (`8/8 -> 100%`), and rolling `30`-fill window recovery (`0%`).
3. **[tests/unit/test_gateway_parity.py](../../tests/unit/test_gateway_parity.py)**: `test_max_toxic_fill_rate_is_label_free_and_matches_ts_gateway` + `4` new TS-exported golden vectors (`29` total).

---

## 10 & 11. Post-Edit Tests Executed, Passed, Failed & Blocked

| Suite / Verification | Command Used | Discovered | Executed | Passed | Failed | Status |
|---|---|---:|---:|---:|---:|---|
| Python `.venv` strict typecheck | `cd src/quant-engine && .\.venv\Scripts\mypy.exe --strict app` | 15 files | 15 | 15 | 0 | **PASSED** (`exit 0`) |
| Python `.venv` full test suite | `cd src/quant-engine && .\.venv\Scripts\pytest.exe -c pyproject.toml -v` | 17 tests | 17 | 17 | 0 | **PASSED** (`148.20s`, `exit 0`) |
| Gateway TS compile & build | `cd src/gateway && npm run build` | project | project | passed | 0 | **PASSED** (`exit 0`) |
| Dashboard TS typecheck | `cd src/dashboard && npx tsc --noEmit` | project | project | passed | 0 | **PASSED** (`exit 0`) |
| Vitest (`PGlite` + `SimulatedRedisStream`) | `cd src/gateway && npx vitest run` | 12 files / 40 tests | 40 | 40 | 0 | **PASSED** (`77.11s`, `exit 0`) |
| Vitest (`AEGIS_TEST_INFRA=real`, **PostgreSQL 18.1**, `REDIS_URL=""`) | `node "...\scratch\run_pg18_phase0_tests.mjs"` (port `55433`, cleaned up) | 12 files / 40 tests | 40 | 40 | 0 | **PASSED** (`30.21s`, `exit 0`; Redis fallback) |
| Golden Vector Export & Check | `node scripts/export_golden_vectors.mjs` + `test_gateway_parity.py` | 29 vectors | 29 | 29 | 0 | **PASSED** (`0` mismatches) |
| Docker Compose + Live Redis (`P0-003`) | `make run` / `make demo` / `REDIS_URL` | — | 0 | 0 | 0 | **`BLOCKED` (Docker/Make/Redis absent)** |

---

## 12. Remaining Risks (Out of Phase 1 Scope; Deferred to Phase 2+)

- **AEGIS-P0-003 (Blocked):** Live Redis `XAUTOCLAIM` recovery & Docker Compose multi-container `< 3 min` startup still require execution on a Docker/Redis host or GitHub Actions runner.
- **Unresolved Phase 0 Findings (`P1`/`P2`/`P3`):** `AEGIS-P1-002` (50-way Postgres `engine_runs` lock contention at `87.24` verdicts/sec), `AEGIS-P1-003` (`NO_GIT_REPO`, stale `SUBMISSION.md`, unauthenticated `/api/*` when `AEGIS_ADMIN_TOKEN` is unset), `AEGIS-P1-004` (external tournament `/api/agent/*` endpoints), `AEGIS-P2-001`–`005` (root `Dockerfile` static UI serving, unused `day_count`, `/api/shock` HTTP fallback & `/api/health` Redis check, 4-symbol UI hardcode in `Dv01GaugePanel` & `ToxicityHeatmap`, YAML DB credential parameterization & bounded `streamDeliveryCounts`), `AEGIS-P3-001`–`003`.

---

## 13. Phase 1 Acceptance Checklist

- [x] `AEGIS-P0-001` remediated with post-commit transactional boundary, immediate feedback dispatch, retry/failure visibility, authorized reset, and `4` regression tests
- [x] `AEGIS-P0-002` remediated with label-free enforcement, market-adjusted + persistent markout classification, fail-closed missing telemetry handling, and `3` gateway tests + parity test
- [x] Python/TypeScript parity re-verified across `29` golden vectors, mutation test, and `5`-seed x `2`-regime E2E gateway runs
- [x] `AEGIS-P1-001` remediated in `Makefile` and `.github/workflows/ci.yml` using canonical `pyproject.toml`
- [x] Existing and new tests executed strictly after final edit (`17/17` pytest, `15/15` mypy, `40/40` Vitest PGlite, `40/40` Vitest Postgres 18)
- [x] `AEGIS-P0-003` explicitly marked `BLOCKED` locally with a 10-step verification runbook
- [x] `NO_GIT_REPO` respected (zero automatic Git initialization or commits)
- [ ] Phase 2 started (**STOPPED — awaiting explicit user authorization**)
