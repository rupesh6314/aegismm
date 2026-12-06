# AegisMM — Phase 1.6 Critical Hardening & Phase 1 Acceptance Report

- **Date:** 2026-12-06
- **Scope:** Phase 1.6 remediation of confirmed critical Phase 1.5 findings (`P15-P0-001`, `P15-P0-002`, `P15-P1-005`, `P15-P1-006`). Zero changes to Avellaneda–Stoikov quoting parameters (`gamma`, `kappa`), inventory caps, risk limits, `aegis.env`, `instruments.json`, or Git state (`NO_GIT_REPO`).
- **Config Provenance:** SHA-256 `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b` (unchanged across Python & TypeScript).

---

## 1. Executive Gate Verdict & Component Verdicts

**PHASE 1.6 SOFTWARE / POSTGRES GATE OUTCOME: `A. PHASE 1 ACCEPTED`** *(with `AEGIS-P0-003` real Redis/Docker execution reported separately as `BLOCKED` on Windows host)*

| Domain | Verdict | Basis (Observed Post-Edit Verification) |
|---|---|---|
| **Execution Safety** | **PASS** | PostgreSQL transactional `policy_outbox` (`004_policy_outbox.sql`), startup `LOCKED`-run recovery (`recoverLockedRun`), multi-instance `FOR UPDATE SKIP LOCKED` lease claiming, explicit ACK (`DELIVERED` only after WS/Redis/HTTP 200), WS `open` replay, Python `event_id` dedup + monotonic halt latch, and rollback atomicity verified across `PGlite` and live `PostgreSQL 18.1` (`43/43` Vitest pass). |
| **Toxicity Protection** | **PASS** | Per-symbol stale isolation (`staleSymbols`) prevents single-symbol missing telemetry from locking all 6 instruments; `5000ms` orphan probe expiry; `fillTsMs DESC` newest-30 sorting; `NaN`/`<=0` mid recovery; DV01/modified-duration peer curve normalization eliminates false positives under `+8/+10 bps` parallel `2Y`–`15Y` yield shifts (`0/6` false toxic). |
| **Security & Input Integrity** | **PASS** | Fail-closed constant-time (`timingSafeEqual` / `hmac.compare_digest`) `AEGIS_ADMIN_TOKEN` enforcement across Gateway (`/api/chaos`, `/api/shock`, `/api/policy/config`, `/api/kill-switch/toggle`, `/api/reset`) and Quant Engine (`/api/chaos`, `/api/shock`, `/api/policy`, `/api/reset`, WS `/ws/stream`), restricted `AEGIS_ALLOWED_ORIGINS` CORS, and pre-math/pre-SQL `INVALID_INPUT` rejection on `NaN`/`Infinity`/negative/non-integer/malformed payloads (`422` / `400`). |
| **Python / TypeScript Parity** | **PASS** | `34/34` TypeScript golden vectors + mutation failure detector + `5x2` E2E Gateway parity + label-free parity + cross-language `ToxicityTracker`/`RegretTracker` parity (`test_gateway_parity.py`, `test_toxicity_parity.py`) all pass cleanly. |
| **Infrastructure** | **BLOCKED** | `AEGIS-P0-003: BLOCKED — REAL REDIS VERIFICATION NOT EXECUTED` (`docker`, `make`, `redis-server` not installed on Windows host; container build & real Redis `XAUTOCLAIM`/DLQ require Linux/Docker CI host). |
| **Tournament Compatibility** | **UNVERIFIED** | External tournament adapter endpoints (`/api/agent/*`, `AEGIS-P1-004`) remain out of Phase 1.6 scope until official Yubi specification is finalized. |
| **Performance** | **CONDITIONAL** | Phase 0 baseline throughput (`87.24 verdicts/sec`, `p99 = 1528 ms` under 50-way concurrent multi-asset load) stems from coarse `engine_runs FOR UPDATE` locking (`AEGIS-P1-002`, deferred to Phase 2+). |

---

## 2. Remediations Implemented

### 2.1 `P15-P0-001`: Crash-Durable Kill-Switch Feedback (`policy_outbox`)
- **Schema & Migration:** Added `policy_outbox` (`event_id`, `run_id`, `event_type`, `payload_json`, `status`, `attempts`, `last_error`, `locked_by`, `locked_until`, `created_at`, `delivered_at`) + index `idx_policy_outbox_status_created` to `src/gateway/src/db/schema.sql` and `src/gateway/src/db/migrations/004_policy_outbox.sql`.
- **Atomic Enqueue:** `executeLockedFillTransaction()` and `checkMarkToMarketDrawdown()` in `src/gateway/src/gateway.ts` insert `'PENDING'` `POLICY_FEEDBACK` outbox events inside the exact PostgreSQL transaction locking `engine_runs` (rollback leaves `policy_outbox` empty).
- **Multi-Instance Claim & ACK:** `flushPolicyOutbox()` claims due rows via `WHERE run_id = $1 AND status = 'PENDING' AND (locked_until IS NULL OR locked_until < NOW()) ... FOR UPDATE SKIP LOCKED`, leases `locked_by`/`locked_until`, attempts WS / Redis `xadd` / HTTP `/api/policy` (`x-aegis-admin-token` attached), marks `'DELIVERED'` strictly on ACK, transitions permanent exhaustion to `'FAILED'`, and exposes `{ pending, delivered, failed }` on `GET /api/health`.
- **Restart & Reconnect Recovery:** `initializeRun()` recovers `'LOCKED'` run state (`runId`, `halted`, `dbLocked`, `haltReason`, `positions`) on gateway boot (`recoverLockedRun: true` in `src/gateway/src/index.ts`; default `false` on isolated multi-run test instances sharing a DB), and `connectToQuantCore()` hooks `ws.on('open')` to flush outbox immediately.
- **Python Consumer Hardening:** `PolicyFeedback` (`src/quant-engine/app/models.py`) carries `event_id`, `run_id`, `reset_authorized`; `QuantSimulationEngine.apply_policy_feedback()` (`src/quant-engine/app/engine.py`) deduplicates `event_id` (`_seen_policy_events`) and enforces a monotonic halt latch rejecting non-authorized `halted=False` payloads while halted.

### 2.2 `P15-P0-002`: Fail-Closed Control-Plane Auth & `NaN`/`Infinity` Input Hardening
- **Gateway Operator Auth (`src/gateway/src/gateway.ts`):** `isAuthorizedOperator()` now fails closed (`false`) whenever `AEGIS_ADMIN_TOKEN` is unset or empty, validates SHA-256 digests with `crypto.timingSafeEqual`, protects all 5 mutating routes (`/api/chaos`, `/api/shock`, `/api/policy/config`, `/api/kill-switch/toggle`, `/api/reset`) returning HTTP `403` when unauthorized, restricts CORS via `AEGIS_ALLOWED_ORIGINS`, validates numeric bounds on `/api/chaos`, `/api/shock`, `/api/policy/config` (`400`), and adds HTTP fallback to `/api/shock` (`AEGIS-P2-003`).
- **Quant Core Auth (`src/quant-engine/app/main.py`):** Added `Depends(require_admin_auth)` using `hmac.compare_digest` (fail closed when `AEGIS_ADMIN_TOKEN` unset) on `/api/chaos`, `/api/shock`, `/api/policy`, `/api/reset` (`403`) and WebSocket `/ws/stream` (`close(code=1008)`), plus `AEGIS_ALLOWED_ORIGINS` CORS filtering. `/health` remains public.
- **Client Integration:** `scripts/demo.mjs` and `src/dashboard/src/App.tsx` forward operator-supplied `x-aegis-admin-token` cleanly (via env / session input) with zero hardcoded secrets.
- **Pre-Math / Pre-SQL Input Validation (`INVALID_INPUT`):** Added `'INVALID_INPUT'` to `src/gateway/src/types.ts`, pre-invariant finite/domain validation (`symbol`, `side`, `fill_price > 0`, `mid_price_at_fill > 0`, integer `quantity > 0`, `quote_age_ms >= 0`, `ts_ms > 0`, `seq >= 0`, finite `snipe_score` & equity context) in `src/gateway/src/invariants.ts` and `src/quant-engine/app/invariant_port.py`, plus non-object JSON/UUID/numeric sanitization in `gateway.ts` (`POST /api/trades` -> `422 INVALID_INPUT`, `persistViolationTx` numeric/string clamping) preventing SQL `500` errors on malformed inputs.

### 2.3 `P15-P1-005` & `P15-P1-006`: Telemetry Isolation, Ordering & DV01 Markout Parity
- **TypeScript (`src/gateway/src/bond_math.ts`, `src/gateway/src/regret.ts`):**
  - Exported `computeModifiedDurationFromPrice` and implemented `computeDv01NormalizedExpectedMoveBps` (`mean peer dP / peerModDur * targetModDur`) wired with `regret.setInstruments(this.instrumentRegistry)`.
  - Isolated missing/invalid telemetry per symbol (`staleSymbols`) rather than locking all 6 instruments on 1 delayed probe; expired orphan probes past `expiryThresholdMs = 5000`; cleared stale flags immediately upon finite positive mid recovery; sorted `getRollingMetrics()` strictly by `(fillTsMs DESC, seq DESC, trade_id DESC)`.
  - Passed `symbolTelemetryStale` cleanly from `gateway.ts` into `validator.evaluateFill()`.
- **Python Parity (`src/quant-engine/app/toxicity.py`, `src/quant-engine/app/strategy_bench.py`):**
  - Created `ToxicityTracker`, `compute_markout_bps`, and `compute_dv01_normalized_expected_move_bps` matching TS `RegretTracker` rules 1-to-1.
  - Replaced raw single-bond 5-tick `true_fv` markout loop in `strategy_bench.py` `run_episode()` with `ToxicityTracker` feeding `telemetry_stale` and `symbol_telemetry_stale` into `evaluate_fill_python_port()`.

---

## 3. Verification Results (Observed After Final Edit)

| Check / Command | Environment | Outcome | Details |
|---|---|---|---|
| `cd src/gateway && npm run build` | Node `v22.13.1`, TS `5.7.2` | **PASS (`0`)** | `tsc --noEmit && tsc` + copied `schema.sql` & migrations `001`–`004` |
| `cd src/dashboard && npx tsc --noEmit` | Node `v22.13.1`, TS `5.7.2` | **PASS (`0`)** | Zero TypeScript errors |
| `node scripts/export_golden_vectors.mjs` | Node `v22.13.1` | **PASS (`0`)** | Exported `34` golden vectors (incl. `symbolTelemetryStale` & `INVALID_INPUT` cases) |
| `cd src/gateway && npx vitest run` | `PGlite 0.2.17` + `SimulatedRedisStream` | **PASS (`0`)** | `12/12` files, `43/43` tests passed in `19.22s` |
| `run_pg18_phase0_tests.mjs` (`AEGIS_TEST_INFRA=real`) | Live **PostgreSQL 18.1** (ephemeral `55433`), `REDIS_URL=""` | **PASS (`0`)** | `12/12` files, `43/43` tests passed in `17.30s` (`PG18_VITEST_EXIT=0`; `SimulatedRedisStream` active for Redis transport) |
| `cd src/quant-engine && .\.venv\Scripts\mypy.exe --strict app` | Python `3.10.11`, `mypy 1.13.0` | **PASS (`0`)** | `Success: no issues found in 16 source files` |
| `cd src/quant-engine && .\.venv\Scripts\pytest.exe -c pyproject.toml -v` | Python `3.10.11`, `pytest 8.3.4` + Node E2E subprocess | **PASS (`0`)** | `23 passed, 1 warning in 47.14s` (`34/34` golden vectors, `5x2` E2E gateway parity, `test_toxicity_parity.py` 4/4, `test_quant_core.py` auth/outbox latch/dedup) |
| Docker Compose & Live Redis (`AEGIS-P0-003`) | Host OS (`win32`) | **BLOCKED** | `docker`, `make`, `redis-server` absent on Windows host |
