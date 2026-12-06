# AegisMM — Phase 0 Independent Repository Audit & Engineering Baseline

- **Audit Date:** 2026-12-05
- **Scope:** Read-only audit of code, schemas, migrations, tests, benchmarks, containers, CI, and documentation (no production code, schema, dependency, or configuration edits made during Phase 0).
- **Git State:** `git version 2.47.1.windows.2` installed; **`NO_GIT_REPO`** (`.git` directory does not exist in workspace; no branch or target commit SHA).
- **Config Provenance (`aegis.env` + `instruments.json`):** Synced SHA-256 `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`.

---

## 1. Executive Summary

AegisMM has a substantial polyglot architecture already implemented across Python (`src/quant-engine`), TypeScript/Node.js (`src/gateway`), PostgreSQL (`schema.sql` + migrations `001`–`003`), React/Vite (`src/dashboard`), and reproducible benchmark tooling (`scripts/`, `bench/`). On this Windows host, **`mypy --strict` (15 Python files), `pytest` (17 tests when invoked with `-c pyproject.toml`), Gateway & Dashboard TypeScript checks, and all 10 Vitest suites (33 tests) under both `PGlite` and live `PostgreSQL 18.1` (`AEGIS_TEST_INFRA=real`) pass cleanly**.

However, Phase 0 identified **confirmed blockers and architectural discrepancies** that prevent declaring the repository submission-ready as-is:
1. **Broken `Makefile` / CI `pytest` invocation (`P1`):** Running `cd src/quant-engine && pytest -v ../../tests/unit ../../tests/chaos` (exact command in `Makefile` and `.github/workflows/ci.yml`) fails test collection across all 5 modules with `ModuleNotFoundError: No module named 'app'` because explicit `../../tests/...` CLI paths move pytest's inferred `rootdir` to `<repo_root>`, bypassing `src/quant-engine/pyproject.toml`.
2. **Untested Container & Real Redis Boundary (`P0` risk / `BLOCKED`):** `docker`, `make`, and `redis-server` are absent on this host. Container builds (`make run` / `make demo`) and live Redis `XAUTOCLAIM` + DLQ crash-recovery tests (`REDIS_URL`-backed `test_idempotency.ts` and `test_hardening.ts`) have never executed locally; Vitest silently falls back to `SimulatedRedisStream`.
3. **External Kill-Switch Feedback & Simulator-Tag Coupling (`P0`):** `submitFillAtomic()` does not directly emit `POLICY_FEEDBACK` if an external `POST /api/trades` request triggers `MAX_DRAWDOWN_KILL_SWITCH`, and the `MAX_TOXIC_FILL_RATE` hard-throttle gate checks `fill.counterparty_type === 'PREDATOR'` (a simulator-only field absent from external tournament orders).
4. **Incomplete Tournament & Submission Packaging (`P1`/`P2`):** No `.git` history exists; `SUBMISSION.md` has placeholder header fields, omits official Section 3 (`User Interface Design`), and cites stale v1 metrics; root `Dockerfile` packages `dashboard/dist` without static serving in `gateway.ts`; two UI panels (`Dv01GaugePanel`, `ToxicityHeatmap`) hardcode 4 of 6 instruments; and bond `day_count` conventions are hashed in config but unused in pricing/YTM math.

---

## 2. Complete Repository Inventory

| Category | Paths Inspected / Present (Excluding `node_modules`, `.venv`, `.mypy_cache`, `.pytest_cache`, `__pycache__`, `dist`) |
|---|---|
| **Root & Config** | `aegis.env`, `instruments.json`, `Makefile`, `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `README.md`, `SUBMISSION.md` |
| **CI** | `.github/workflows/ci.yml` |
| **Python Quant Core (`src/quant-engine/`)** | `pyproject.toml`, `requirements.lock`, `Dockerfile`, `.dockerignore`, `app/__init__.py`, `app/bond_analytics.py`, `app/chaos.py`, `app/config.py`, `app/engine.py`, `app/invariant_port.py`, `app/main.py`, `app/market_sim.py`, `app/models.py`, `app/postmortem.py`, `app/predator.py`, `app/quoter.py`, `app/strategy.py`, `app/strategy_bench.py`, `app/transport.py` |
| **Node.js Gateway (`src/gateway/`)** | `package.json`, `package-lock.json`, `tsconfig.json`, `vitest.config.ts`, `Dockerfile`, `.dockerignore`, `src/bond_math.ts`, `src/config.ts`, `src/gateway.ts`, `src/index.ts`, `src/invariants.ts`, `src/regret.ts`, `src/types.ts`, `src/db/client.ts`, `src/db/schema.sql`, `src/db/migrations/001_add_order_id_idempotency.sql`, `src/db/migrations/002_order_verdicts_and_migrations.sql`, `src/db/migrations/003_instrument_registry_terms.sql` |
| **React Dashboard (`src/dashboard/`)** | `package.json`, `package-lock.json`, `tsconfig.json`, `vite.config.ts`, `tailwind.config.js`, `postcss.config.js`, `index.html`, `nginx.conf`, `Dockerfile`, `.dockerignore`, `src/App.tsx`, `src/main.tsx`, `src/index.css`, `src/types.ts`, `src/components/Dv01GaugePanel.tsx`, `src/components/RegretPnlChart.tsx`, `src/components/ToxicityHeatmap.tsx` |
| **Test Suites (`tests/`)** | `tests/fixtures/gateway_golden_vectors.json`, `tests/helpers/sim_redis.ts`, `tests/helpers/test_infra.ts`, `tests/chaos/test_chaos_pipeline.py`, `tests/chaos/test_flash_crash.ts`, `tests/unit/test_gateway_parity.py`, `tests/unit/test_invariants_unit.ts`, `tests/unit/test_jump_detector.py`, `tests/unit/test_quant_core.py`, `tests/unit/test_strategy_bench_repro.py`, `tests/invariants/test_all_invariants.ts`, `tests/invariants/test_clock_skew.ts`, `tests/invariants/test_concurrent_duplicate.ts`, `tests/invariants/test_hardening.ts`, `tests/invariants/test_idempotency.ts`, `tests/invariants/test_instrument_registry.ts`, `tests/invariants/test_latency_attack.ts`, `tests/invariants/test_race_condition.ts` |
| **Scripts & Benchmarks** | `scripts/bench_pipeline.mjs`, `scripts/demo.mjs`, `scripts/export_golden_vectors.mjs`, `scripts/run_bench.mjs`, `scripts/verify_parity_e2e.mjs`, `bench/RESULTS.md`, `bench/results.json`, `bench/throwaway_narrow_lock.json` |

---

## 3. Implementation Verification Matrix

| Claimed Component | Classification | Primary Evidence & Notes |
|---|---|---|
| Shared config sync (`aegis.env`) | **IMPLEMENTED AND VERIFIED** | `src/quant-engine/app/config.py` and `src/gateway/src/config.ts` parse `aegis.env` with env override; verified via `test_hardening.ts`. |
| Instrument registry sync (`instruments.json`) | **PARTIALLY IMPLEMENTED** | Python `config.py` & Node `config.ts` load all 6 instruments cleanly, **but** `market_sim.py` `DEFAULT_INSTRUMENTS` still hardcodes 4 and UI `Dv01GaugePanel.tsx` / `ToxicityHeatmap.tsx` hardcode 4. |
| SHA-256 config validation | **IMPLEMENTED AND VERIFIED** | Canonical SHA-256 matches identically (`269c5e...`) across Python and Node; `processTickEnvelope` rejects mismatches (`CONFIG_HASH_MISMATCH`), verified in `test_hardening.ts`. |
| Bond YTM solver | **PARTIALLY IMPLEMENTED** | Safeguarded Newton-Raphson + bisection fallback implemented in `bond_analytics.py` and `bond_math.ts` (`test_quant_core.py`, `test_instrument_registry.ts`); however `day_count` conventions (`ACT/ACT`, `ACT/365`, `30/360`) are not incorporated in cash-flow discounting. |
| Duration & DV01 calculations | **IMPLEMENTED AND VERIFIED** | `compute_bond_risk_metrics` and `compute_portfolio_dv01` in `bond_analytics.py`, plus `computeUnitDv01FromPrice` in `bond_math.ts`, verified in unit/invariant tests. |
| Ornstein–Uhlenbeck simulation | **IMPLEMENTED AND VERIFIED** | `InstrumentState.step()` in `market_sim.py` implements OU drift toward `anchor_price`. |
| Brownian diffusion & random jumps | **IMPLEMENTED AND VERIFIED** | Gaussian diffusion + Poisson-like discrete jump arrival (`jump_prob`, `jump_bps`) + EWMA variance tracking in `market_sim.py`. |
| Synthetic L2 order books | **IMPLEMENTED AND VERIFIED** | `InstrumentState.build_l2_book()` builds 5-level bid/ask depth and merges active/throttled/frozen MM quotes. |
| Avellaneda–Stoikov quoting | **IMPLEMENTED AND VERIFIED** | `AvellanedaStoikovQuoter.compute_quote()` implements reservation skew, optimal spread, tick rounding, and inventory throttling (`test_quant_core.py`). |
| Predator agent | **IMPLEMENTED AND VERIFIED** | `AdversarialPredator` (`predator.py`) computes stale-quote / fair-value edge and generates `PREDATOR` vs `NOISE_FLOW` proposals. |
| Chaos pipeline | **IMPLEMENTED AND VERIFIED** | `ChaosPipeline` (`chaos.py`) applies bounded queue latency and packet loss (`test_chaos_pipeline.py`). |
| Jump-volatility detector | **IMPLEMENTED AND VERIFIED** | `JumpVolatilityDetector` (`strategy.py`) tracks return z-score and smoothed EWMA vol ratio with pause & linear decay cooldown (`test_jump_detector.py`). |
| Strategy baselines | **IMPLEMENTED AND VERIFIED** | `NaiveFixedSpread`, `NaiveWithGuards`, `ASNoDefense`, `ASSimpleCircuitBreaker`, and `AegisMM` share `MarketMakingStrategy` (`strategy.py`, `strategy_bench.py`). |
| Python/TypeScript invariant parity | **IMPLEMENTED AND VERIFIED** | `test_gateway_parity.py` verifies `evaluate_fill_python_port` against 25 TypeScript golden vectors (plus mutation failure test) and 5-seed x 2-regime E2E gateway runs. |
| PostgreSQL execution gateway | **IMPLEMENTED AND VERIFIED** | `AegisGateway` serializes fills in `READ COMMITTED` transactions locking `engine_runs` and ordered `positions` rows (`SELECT ... FOR UPDATE`); verified on live PostgreSQL 18 (`test_race_condition.ts` 50-way race). *(Minor P0 gap on external `POST /api/trades` kill-switch feedback timing.)* |
| Idempotency (`order_id`) | **IMPLEMENTED AND VERIFIED** | Pre-invariant `order_verdicts` lookup + `trades(order_id)` `UNIQUE` + `ON CONFLICT DO NOTHING` loser handling verified across 50 pooled connections (`test_concurrent_duplicate.ts`, `test_hardening.ts`). |
| Redis recovery (`XAUTOCLAIM` & DLQ) | **PARTIALLY IMPLEMENTED / BLOCKED** | Code implemented in `gateway.ts` (`processStreamMessages`, `reclaimPendingEntries`, DLQ) and `transport.py`, and verified against `SimulatedRedisStream`, **but BLOCKED for real Redis (`redis-server` absent on host)**. |
| Regret tracker | **IMPLEMENTED AND VERIFIED** | `RegretTracker` (`regret.ts`) tracks `+100ms`/`+500ms`/`+1000ms` markouts, persists `regret_observations`, and updates rolling toxic rate and 5s heatmap buckets. |
| Mission Control dashboard | **PARTIALLY IMPLEMENTED** | Live WS telemetry, KPI strip, Quote Ladder, Regret Chart, Chaos controls, and Audit Log compile cleanly (`tsc --noEmit` exit `0`), **but** `Dv01GaugePanel` and `ToxicityHeatmap` omit 2 of 6 instruments, and root `Dockerfile` fails to serve `dashboard/dist`. |

---

## 4. Test Execution Results (Phase 0 Baseline)

### A. Summary Table

| Suite / Check | Environment / Infra | Discovered | Executed | Passed | Failed | Skipped / Blocked | Exit Code |
|---|---|---:|---:|---:|---:|---|---:|
| Python global `mypy` / `pytest` (`Makefile` cmd) | Windows Python 3.10.11 (global) | 5 files (collection failed) | 0 | 0 | 5 collection errors | Global `mypy` missing; collection failed | `2` |
| Python `.venv` `mypy --strict app` | `.venv` (`mypy 1.13.0`) | 15 files | 15 files | 15 files | 0 | 0 | `0` |
| Python `.venv` exact `Makefile` cmd | `.venv` (`pytest 8.3.4`) | 5 files (collection failed) | 0 | 0 | 5 collection errors | Bypassed `pyproject.toml` (`ModuleNotFoundError: app`) | `2` |
| Python `.venv` `pytest -c pyproject.toml -v` | `.venv` (`pytest 8.3.4`) + Node/PGlite subprocess | 17 tests | 17 | 17 | 0 | 0 | `0` |
| Gateway TypeScript (`tsc --noEmit`) | Node v22.13.1 (`typescript 5.7.2`) | project | project | passed | 0 | 0 | `0` |
| Dashboard TypeScript (`tsc --noEmit`) | Node v22.13.1 (`typescript 5.7.2`) | project | project | passed | 0 | 0 | `0` |
| Gateway Vitest (`npm test` / default) | Node v22.13.1 + `PGlite 0.2.17` + `SimulatedRedisStream` | 10 files / 33 tests | 33 | 33 | 0 | 0 | `0` |
| Gateway Vitest (`AEGIS_TEST_INFRA=real`) | Node v22.13.1 + live **PostgreSQL 18.1** (`55433`, ephemeral), **`REDIS_URL=""`** | 10 files / 33 tests | 33 | 33 | 0 | **Real Redis path BLOCKED** (`SimulatedRedisStream` fallback active) | `0` |
| Docker Compose (`make run` / `make demo`) | Host OS | — | 0 | 0 | 0 | **BLOCKED** (`docker`, `make`, `redis-server` not installed) | N/A |

### B. Exact Commands & Observed Outputs

1. **Global Python check (failed):**
   - Command: `cd src/quant-engine; mypy --strict app; pytest -v ../../tests/unit ../../tests/chaos`
   - Result: `mypy` not recognized; global `pytest 8.2.0` exited `2` (`5 errors during collection`: `No module named 'app'`).
2. **Python `.venv` `mypy` + `Makefile` `pytest` repro + `pyproject.toml` `pytest`:**
   - Command: `cd src/quant-engine; .\.venv\Scripts\mypy.exe --strict app; .\.venv\Scripts\pytest.exe -v ../../tests/unit ../../tests/chaos; .\.venv\Scripts\pytest.exe -c pyproject.toml -v`
   - Outputs:
     - `mypy`: `Success: no issues found in 15 source files` (exit `0`).
     - `Makefile` `pytest` invocation: `collecting ... collected 0 items / 5 errors` (`ModuleNotFoundError: No module named 'app'`, exit `2`).
     - `pytest -c pyproject.toml -v`: `17 passed in 253.54s (0:04:13)` (exit `0`).
3. **Gateway & Dashboard Typecheck + Vitest (`PGlite`):**
   - Command: `cd src/gateway; npx tsc --noEmit; npx vitest run; cd ../dashboard; npx tsc --noEmit`
   - Outputs: `GW_TSC=0`, `Test Files 10 passed (10), Tests 33 passed (33)` in `73.78s`, `DASH_TSC=0`.
4. **Vitest Real PostgreSQL 18.1 (`AEGIS_TEST_INFRA=real`, ephemeral scratch cluster on port `55433`):**
   - Runner: `node "...\scratch\run_pg18_phase0_tests.mjs"` (invoked `initdb`, `pg_ctl`, `npx vitest run` with `AEGIS_TEST_INFRA=real`, `REDIS_URL=""`, cleaned up cluster in `finally`).
   - Outputs: `Test Files 10 passed (10), Tests 33 passed (33)` in `38.88s` (`PG18_VITEST_EXIT=0`), including 50-connection `FOR UPDATE` race (`3200ms`) and 50-connection concurrent duplicate `order_id` (`3548ms`).

---

## 5. Security & Configuration Findings

1. **Environment & Secret Handling:** Config parameters live in `aegis.env` and `instruments.json` without API keys or secrets. However, `docker-compose.yml` and `.github/workflows/ci.yml` contain static development database credentials (`POSTGRES_PASSWORD` and inline `DATABASE_URL` strings) directly in YAML rather than env/secret injection.
2. **Unauthenticated Control Plane + Wildcard CORS:** `gateway.ts` registers `app.use(cors())` globally and exposes state-mutating endpoints (`POST /api/kill-switch/toggle`, `POST /api/policy/config`, `POST /api/reset`, `POST /api/chaos`, `POST /api/shock`, `POST /api/trades`) with no authentication or origin restriction. Acceptable only for localhost/isolated evaluation containers.
3. **Strict Startup Config Validation & Fail-Closed Defaults:** `config.ts` validates numeric bounds, enum values, blackout `HH:MM` ranges, and `instruments.json` schema (`ConfigValidationError` throws on bad startup config). `InvariantValidator` defaults to fail-closed (`UNKNOWN_INSTRUMENT`, `KILL_SWITCH_ACTIVE`, `CLOCK_SKEW_EXCEEDED`, `CONFIG_HASH_MISMATCH`).
4. **Dependency Pinning:** All manifests are strictly pinned (`src/quant-engine/requirements.lock`, `src/gateway/package-lock.json`, `src/dashboard/package-lock.json`, pinned Docker base tags `python:3.10.15-slim`, `node:22.13.1-slim`, `nginx:1.27.3-alpine`, `postgres:16.6-alpine`, `redis:7.4.1-alpine`, and GitHub Actions pinned to exact tags `v4.2.2`, `v5.3.0`, `v4.1.0`). *Minor note:* host runs Python `3.10.11` while CI/Docker pin `3.10.15`, and host runs PostgreSQL `18.1` while Compose/CI pin `postgres:16.6-alpine`.
5. **Kill-Switch Behavior:** Halts via `MAX_DRAWDOWN_KILL_SWITCH` or `POST /api/kill-switch/toggle` lock `engine_runs.status = 'LOCKED'` inside Postgres (`halted = TRUE`), persisting across `SELECT ... FOR UPDATE`.
6. **Logging:** Quant Engine and Gateway log config SHA-256 hashes and errors concisely via stdout/stderr without printing secrets.

---

## 6. Architectural Consistency Findings

| Check | Status / Verdict | Evidence & Discrepancy Details |
|---|---|---|
| Python vs Node instrument definitions | **Partially Inconsistent** | Both read `instruments.json` accurately at runtime (`6` symbols), **but** `market_sim.py` `DEFAULT_INSTRUMENTS` fallback has only `4` bonds and `Dv01GaugePanel.tsx` / `ToxicityHeatmap.tsx` hardcode only `4` bonds. |
| Config hashes match | **Consistent** | Identical SHA-256 `269c5e...` across Python `compute_config_hash` and TS `computeConfigHash`, enforced fail-closed in `processTickEnvelope`. |
| Quote identifiers consistency | **Consistent** | `QuoteEvent.quote_id` (`uuid4`) propagates cleanly from Python `quoter.py` into `FillProposal.quote_id` and Postgres `quotes`/`trades`. *(Fast-path simulation uses deterministic `fast-{seq}-{symbol}` via `model_construct`.)* |
| Timestamps & clock-skew units | **Consistent** | Both languages use Unix epoch milliseconds (`ts_ms`, `quote_issued_ts_ms`, `quote_age_ms`) and exact `abs(gatewayNowMs - (quote_issued_ts_ms + quote_age_ms)) > maxClockSkewMs`. |
| Price & yield conventions | **Mostly Consistent (Day-Count Ignored)** | Python `solve_ytm_newton_raphson` and TS `solveYtmPctFromPrice` use identical semi-annual compounding math (`tolerance 1e-9`, `maxIter 50`); neither applies the `day_count` convention stored in `instruments.json` / Postgres `instruments`. |
| PostgreSQL transaction protection | **Consistent** | `executeLockedFillTransaction` acquires `FOR UPDATE` on `engine_runs` and sorted `positions` in `READ COMMITTED` before evaluating invariants and writing `trades`/`positions`/`order_verdicts`. |
| Duplicate execution prevention | **Consistent** | Pre-invariant `order_verdicts` check + `UNIQUE` on `trades(order_id)` + `ON CONFLICT DO NOTHING` loser branch prevent double-allocation across retries and 50 pooled connections. |
| Gateway feedback to Quant Engine | **Minor Gap** | Tick-path rejections and MTM kill switch send `POLICY_FEEDBACK`; however `submitFillAtomic()` itself does **not** trigger `sendPolicyFeedback` when invoked via external `POST /api/trades`, and `/api/shock` / `/api/reset` lack HTTP fallback when `quantWs` is down. |
| Dashboard authoritative backend data | **Consistent (with UI symbol truncation)** | Dashboard consumes live WebSocket `SNAPSHOT` / `TICK_UPDATE` directly from Gateway Postgres/tracker state; only UI rendering truncates `GOVT-2Y` and `INFRA-15Y` in 2 components. |

---

## 7. Benchmark Baseline (Recorded Artifacts Inspected, Not Re-Executed)

Inspected [bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md), [bench/results.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/results.json), [scripts/run_bench.mjs](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/run_bench.mjs), and [scripts/bench_pipeline.mjs](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/scripts/bench_pipeline.mjs). Benchmarks were **not** re-run during Phase 0.

- **Reproducibility & Anti-Overfitting Controls:** Seeds split cleanly (`1..20` dev, `21..40` val, `1001..1050` previously seen reclassified dev, `3001..3050` fresh unseen held-out). Paired market paths within each seed compare 6 strategies (`AegisMM`, `AS_SimpleCircuitBreaker`, `AS_NoDefense`, `AS_NoDefense_KillSwitch`, `NaiveWithGuards`, `NaiveFixedSpread`) across 6 regimes (`calm`, `high_volatility`, `jump_flash_crash`, `extreme_crash`, `predator_on`, `latency_attack`), `100 ticks x 6 bonds` (`dt=0.1s`). Strategy eval uses `evaluate_fill_python_port` parity-checked against TS golden vectors + E2E runs.
- **Recorded Held-Out Strategy Summary (`LOCAL`, `2026-12-04T21:10:39.374Z`, `3001..3050`, `0` violations committed):**
  - `calm`: `AegisMM` `13.06 USD` mean (`100.0%` uptime) trails `NaiveWithGuards` / `NaiveFixedSpread` (`13.80 USD`, `100.0%` uptime).
  - `high_volatility`: `AegisMM` `-1.33 USD` (`100.0%` uptime, `58.7` fills) vs `AS_SimpleCircuitBreaker` `+0.31 USD` (`6.5%` uptime, `2.8` fills) and `AS_NoDefense` `-73.83 USD`.
  - `jump_flash_crash`: `AegisMM` leads at `-4.48 USD` (`94.0%` uptime) vs `AS_SimpleCircuitBreaker` `-44.27 USD` (`16.7%` uptime) and `NaiveFixedSpread` `-456.52 USD`.
  - `extreme_crash`: `AegisMM` `-2.67 USD` (`91.0%` uptime, `0/50` kill switches) vs `AS_NoDefense_KillSwitch` `-2164.37 USD` (`50/50` kill switches, max overshoot `1178.08 USD`) and `NaiveFixedSpread` `-5749.22 USD`.
  - `predator_on`: `AegisMM` leads at `+10.68 USD` (`100.0%` uptime) vs `NaiveFixedSpread` `+1.64 USD`.
  - `latency_attack`: `AegisMM` `+0.82 USD` (`100.0%` uptime, `3.9` fills) vs `AS_SimpleCircuitBreaker` `+2.23 USD` (`40.3%` uptime) and `NaiveFixedSpread` `-107.77 USD`.
- **Recorded Live Postgres 18.1 Pipeline Throughput & Contention (`bench_pipeline.mjs`, Redis excluded):**
  - `concurrency_1`: `115.90 verdicts/sec`, `p50=8.317 ms`, `p99=23.131 ms`.
  - `concurrency_10`: `151.72 verdicts/sec`, `p50=65.276 ms`, `p99=139.942 ms`.
  - `same_asset_50way`: `166.98 verdicts/sec`, `p50=332.583 ms`, `p99=839.034 ms` (`Lock:tuple=22524`).
  - `diff_asset_50way`: `87.24 verdicts/sec`, `p50=528.918 ms`, `p99=1528.241 ms` (`Lock:tuple=35723`).
  - Recorded throwaway narrow-lock measurement (not merged): `1877.96 verdicts/sec` (`p99=71.963 ms`) on `diff_asset_50way_narrow`.

---

## 8. Prioritized Defect Register (Updated After Phase 2)

| ID | Sev | Phase 0 State | Phase 2 Status | Affected File & Component | Technical Explanation & Evidence | Potential Impact | Recommended Correction & Required Test |
|---|---|---|---|---|---|---|---|
| **AEGIS-P0-001** | **P0** | Confirmed | **FIXED (Phase 1.6)** | `src/gateway/src/gateway.ts`, `db/migrations/004_policy_outbox.sql`, `app/engine.py` | Phase 1 added immediate post-commit WS/Redis/HTTP feedback; Phase 1.6 resolved `P15-P0-001` via transactional `policy_outbox`, startup `LOCKED`-run recovery, `FOR UPDATE SKIP LOCKED` lease claims, WS `open` replay, and Python `event_id` dedup + halt latch. | Was lost on Gateway crash/restart pre-ACK. | Verified on `PGlite` and `PostgreSQL 18.1` (`test_p0_kill_switch_feedback.ts` `6/6`). |
| **AEGIS-P0-002** | **P0** | Confirmed | **FIXED (Phase 1.6)** | `invariants.ts`, `regret.ts`, `invariant_port.py`, `toxicity.py`, `strategy_bench.py` | Phase 1 enforced label-free toxicity; Phase 1.6 resolved `P15-P1-005`/`P15-P1-006` with per-symbol `staleSymbols`, `5000ms` orphan expiry, `fillTsMs DESC` sorting, DV01/modified-duration peer normalization (`2Y`–`15Y`), `INVALID_INPUT` finite guards (`P15-P0-002`), and `ToxicityTracker` wiring in `strategy_bench.py`. | Was vulnerable to 1-fill global deadlock & curve dispersion. | Verified (`test_p0_toxicity.ts` `4/4`, `test_toxicity_parity.py` `4/4`, `34/34` golden vectors). |
| **AEGIS-P0-003** | **P0** | Suspected / Environment-Blocked | **BLOCKED (Host Lacks Docker/Redis)** | `docker-compose.yml`, `Makefile`, `tests/invariants/test_idempotency.ts#L106`, `gateway.ts` | Container build (`make demo` / `make run`) and live Redis `XAUTOCLAIM`/DLQ path have never executed on this host (`docker`, `make`, `redis-server` missing). | Instant disqualification if container build or Redis recovery fails in Linux/Docker evaluation. | Reproducible 10-step runbook documented in `PHASE_1_REMEDIATION_REPORT.md`; run on Docker/CI host. |
| **AEGIS-P1-001** | **P1** | Confirmed | **FIXED (Phase 1)** | `Makefile#L37`, `.github/workflows/ci.yml#L62`, `src/quant-engine/pyproject.toml` | `pytest -v ../../tests/unit ../../tests/chaos` bypassed `pyproject.toml` (`No module named 'app'`). Fixed to `pytest -c pyproject.toml -v` in `Makefile` & `ci.yml` (`17/17` pass). | Was breaking `make test` and CI Python checks. | Resolved in Phase 1 (`pytest -c pyproject.toml -v`). |
| **AEGIS-P1-002** | **P1** | Confirmed | **FIXED (Phase 2C)** | `src/gateway/src/gateway.ts`, `db/migrations/005_perf_indexes_and_run_aggregates.sql`, `db/client.ts` | Replaced unconditional global `engine_runs FOR UPDATE` + 6-row `positions` lock with 2-path ACID sharding (`FOR SHARE` + per-symbol `positions FOR UPDATE` + conserved budget slices) and `PG_POOL_MAX=100`; peak `2,100.63 v/s` (`c=10`), `803.04 v/s` at `c=50` (`p99=240.43 ms`), `0` errors/deadlocks. | Was capping 50-way load at `87.24 v/s` (`p99=1528 ms`). | Verified in `PHASE_2_DATABASE_BENCHMARK.md` + `test_race_condition.ts` (`48`-way cross-symbol test). |
| **AEGIS-P1-003** | **P1** | Confirmed | Partially Fixed (Phase 1.6 Auth/CORS) | `SUBMISSION.md`, root (`NO_GIT_REPO`), `gateway.ts`, `main.py` | Fail-closed `AEGIS_ADMIN_TOKEN` + CORS active; remaining: `.git` repo/commit SHA & updating `SUBMISSION.md` to 8-section `<=800`-word template with Phase 2 metrics. | Administrative disqualification or point loss on documentation/deadline cutoff. | Update `SUBMISSION.md` with final metrics; `git init` and freeze commit SHA when authorized. |
| **AEGIS-P1-004** | **P1** | Confirmed | **Deferred (`NOT APPLICABLE` in Phase 2E)** | `src/quant-engine/app/main.py`, `app/strategy.py`, `docs/tournament/REQUIREMENTS_GAP_ANALYSIS.md` | Official Yubi tournament wire spec unavailable; per Phase 2 rule 5 & 2E, zero `/api/agent/*` endpoints fabricated. Strategy boundary `MarketMakingStrategy` remains adapter-ready. | Cannot integrate until official Yubi spec arrives. | Implement isolated protocol adapter once organizer spec is supplied. |
| **AEGIS-P2-001** | **P2** | Confirmed | **FIXED (Phase 2B)** | `Dockerfile#L17-L26`, `src/gateway/src/gateway.ts` | `registerRoutes()` now conditionally mounts `express.static` + SPA fallback when `dashboard/dist/index.html` exists. | Single-container root image previously returned 404 on `/`. | Build/run root container once `docker` is available (`AEGIS-P0-003`). |
| **AEGIS-P2-002** | **P2** | Confirmed | Open (Phase 3+) | `bond_analytics.py`, `bond_math.ts`, `instruments.json` | `day_count` (`ACT/ACT`, `ACT/365`, `30/360`) is read and hashed into `config_hash` but unused in cash-flow period calculations. | Day-count mismatch if non-integer tenors or accrued-interest evaluation is introduced. | Implement explicit year-fraction / day-count helper in Python and TS with cross-language unit parity test. |
| **AEGIS-P2-003** | **P2** | Confirmed | **FIXED (Phase 2B)** | `src/gateway/src/gateway.ts` | `/api/shock` HTTP fallback added (Phase 1.6) and `/api/health` `quantConnected` aligned with `buildSnapshot()` including `redisStreamActive` (Phase 2B). | Was misreporting `quantConnected=false` in pure-Redis mode. | Verified via code audit & TypeScript build; runtime Redis probe tracks under `AEGIS-P0-003`. |
| **AEGIS-P2-004** | **P2** | Confirmed | **FIXED (Phase 2F)** | `Dv01GaugePanel.tsx`, `ToxicityHeatmap.tsx`, `App.tsx` | Replaced hardcoded 4-symbol arrays with dynamic all-6-instrument symbol resolution (`GOVT-2Y`..`INFRA-15Y`) plus execution/outbox/Redis diagnostics & `SIMULATED QUANT` badge. | Previously hid 2 of 6 active bonds in risk/toxicity UI panels. | Verified via `cd src/dashboard && npx tsc --noEmit && npm run build`. |
| **AEGIS-P2-005** | **P2** | Confirmed | **FIXED (Phase 2B)** | `docker-compose.yml`, `gateway.ts`, `transport.py` | Parameterized Compose DB/admin credentials via env defaults, bounded `streamDeliveryCounts` (`5000` cap), iterated `xautoclaim` cursor, and added reconnect loops. | Secret-scanner noise; unbounded delivery-map growth; `xautoclaim` truncation >20 entries. | Verified by TS/Python static checks + `test_idempotency.ts`; real Redis runtime tracks under `AEGIS-P0-003`. |
| **AEGIS-P3-001** | **P3** | Confirmed | Open (Phase 2+) | `src/quant-engine/app/market_sim.py#L11-L60` | `DEFAULT_INSTRUMENTS` still defines 4 instruments instead of 6 (`instruments.json`). | Direct `MarketSimulator()` calls without explicit `specs` use 4 assets instead of 6. | Sync `DEFAULT_INSTRUMENTS` or require registry specs explicitly. |
| **AEGIS-P3-002** | **P3** | Confirmed | Open (Phase 2+) | `src/quant-engine/app/postmortem.py`, `src/dashboard/src/App.tsx#L199` | UI button `"AI Post-Mortem"` invokes deterministic `if/else` template string builder (`deterministic_quant_attribution`). | Minor terminology mismatch in defense Q&A if called LLM-based. | Rename button/label cleanly or clarify in documentation. |
| **AEGIS-P3-003** | **P3** | Confirmed | Open (Phase 2+) | `bench/throwaway_narrow_lock.json` | Scratch/throwaway measurement file exists alongside committed benchmark outputs. | Minor repository clutter. | Remove or relocate to docs/archive before final commit. |

---

## 9. Environment Limitations

- **Host OS:** Windows (`win32 10.0.26300`), Python `3.10.11` (global + `.venv`), Node `v22.13.1`, PostgreSQL `18.1` (`C:\Program Files\PostgreSQL\18\bin`), Git `2.47.1.windows.2`.
- **Missing Tools (`BLOCKED` Locally):** `docker`, `make`, and `redis-server` are not installed. Consequently:
  - Docker builds (`Dockerfile`, `docker-compose.yml`), nginx dashboard proxying, and `< 3 min` cold-start timing (`make run`, `make demo`) could not be executed.
  - Real Redis Streams tests (`XAUTOCLAIM`, `XPENDING` delivery count enforcement, and DLQ routing under `REDIS_URL`) were not exercised; Vitest used `SimulatedRedisStream`.
- **Version Drift Across Environments:** Host uses PostgreSQL `18.1` and Python `3.10.11`, whereas Compose/CI pin `postgres:16.6-alpine` and `python:3.10.15-slim`.

---

## 10. Recommended Remediation Order (Do Not Execute Until Authorized)

1. **Fix Immediate CI/Build Failures (`AEGIS-P1-001`, `AEGIS-P2-001`, `AEGIS-P2-003`):** Fix `Makefile` / `ci.yml` `pytest -c pyproject.toml -v`, wire root `Dockerfile` static UI serving (or clarify role), and add HTTP fallback + `quantConnected` parity in `gateway.ts`.
2. **Harden Execution Safety & Label-Free Toxicity (`AEGIS-P0-001`, `AEGIS-P0-002`):** Emit `sendPolicyFeedback()` immediately on `submitFillAtomic()` lock activation; evaluate whether `MAX_TOXIC_FILL_RATE` should throttle without `counterparty_type === 'PREDATOR'` (and re-run full parity + held-out benchmark if policy logic changes).
3. **Tournament & UI Completeness (`AEGIS-P1-004`, `AEGIS-P2-004`, `AEGIS-P3-001`):** Expose `/api/agent/*` external tournament endpoints wrapping `AegisMMStrategy`, display all 6 symbols in `Dv01GaugePanel` & `ToxicityHeatmap`, and sync `DEFAULT_INSTRUMENTS`.
4. **Verify Real Container + Redis Stack (`AEGIS-P0-003`):** Run `make demo` and `AEGIS_TEST_INFRA=real` with real `redis:7.4.1-alpine` + `postgres:16.6-alpine` via Docker / GitHub Actions.
5. **Finalize Submission & Freeze Git (`AEGIS-P1-003`):** Initialize Git, clean `bench/throwaway_narrow_lock.json`, rewrite `SUBMISSION.md` strictly to Yubi's 8-section `<= 800`-word specification with final metrics & SHA, and freeze before Sunday 5:00 PM IST.

---

## 11. Phase 0 Acceptance Checklist

- [x] Complete repository inventory documented (`src/`, `tests/`, `scripts/`, `bench/`, Docker, CI, configs, docs)
- [x] Existing implementations inspected across Python, TypeScript, SQL, React, and benchmarks
- [x] Safe test suites executed and recorded verbatim (with failures/blocks explicitly reported)
- [x] Security, configuration consistency, and architectural parity audited without altering code/configs
- [x] Confirmed defects distinguished from suspected/environment-blocked risks in Defect Register
- [x] Recorded benchmark baseline documented without fabricating or overstating results
- [x] Zero unauthorized edits made to algorithms, schemas, migrations, configs, or dependencies
- [x] Report written to `docs/audit/PHASE_0_BASELINE_REPORT.md`
- [ ] Phase 1 started (**STOPPED — awaiting explicit user authorization**)
