# AegisMM — Phase 1.5 Independent Verification & Acceptance Audit

- **Audit Role:** Independent Senior Quantitative Systems Engineer, Trading Infrastructure Auditor, Distributed Systems Engineer, and Security Reviewer
- **Date:** 2026-12-05
- **Scope:** Strictly read-only post-Phase-1 verification audit (`NO_GIT_REPO`; zero source, test, fixture, schema, dependency, or configuration edits).
- **Config Hash Inspected:** `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b`

---

## 1. Executive Verdict

**FINAL GATE OUTCOME: `C. PHASE 1 REJECTED`**

Phase 1 delivered genuine improvements: post-commit state transition ordering in `AegisGateway`, multi-channel best-effort feedback (`WS` / `Redis` / `HTTP`), label-free `MAX_TOXIC_FILL_RATE` checks in TypeScript & Python (`29/29` golden parity vectors, `17/17` pytest, `15/15` `mypy --strict`), and canonical `pytest -c pyproject.toml -v`.

However, **independent line-by-line code and failure-mode auditing confirmed unresolved critical execution-safety, crash-durability, telemetry-deadlock, and security defects** alongside **blocked container/Redis infrastructure verification (`P0-003`)**:
1. **No Crash-Durable Feedback Outbox (`P15-P0-001`, Confirmed Defect):** `policyFeedbackPendingRetry`, `pendingFeedbackRejectedIds`, and `halted` exist **only in RAM**. If PostgreSQL commits `LOCKED` and the Gateway restarts (`index.ts#L20`), `initializeRun()` creates a fresh `RUNNING` run and **never recovers or delivers pending kill-switch feedback** to Python. `connectToQuantCore()` also lacks an `on('open')` feedback sync on WS reconnect.
2. **Unauthenticated Risk-Limit Mutation & `NaN` Invariant Bypass (`P15-P0-002`, Confirmed Defect):** `POST /api/policy/config` (`gateway.ts#L1537`) is completely unauthenticated (even when `AEGIS_ADMIN_TOKEN` is set!), letting any caller relax `maxDrawdownPct` or `maxQuoteAgeMs`; additionally, `invariants.ts` numeric comparisons (`NaN > threshold`) fail open on `NaN` payloads in `POST /api/trades`.
3. **Single-Observation Global Telemetry Deadlock (`P15-P1-005`, Confirmed Defect):** `(overdueUnsettledCount > 0 && with500.length === 0)` (`regret.ts#L248`) causes **one single missing markout observation** at run start to lock non-risk-reducing trading across all 6 instruments indefinitely because orphaned `this.pending` probes never expire.
4. **Infrastructure & Tournament Unverified:** Real Redis `XAUTOCLAIM` + Docker Compose `< 3 min` cold-boot (`P0-003`) are **BLOCKED** locally (`docker`, `make`, `redis-server` missing), and Yubi external tournament compatibility (`P1-004`) is **UNVERIFIED**.

### Component Gate Breakdown

| Pillar | Verdict | Justification |
|---|---|---|
| **Execution safety** | **FAIL** | PostgreSQL transaction boundaries & single-process locks pass (`40/40` Postgres 18), **but** kill-switch feedback durability is RAM-only (lost on Gateway crash/restart) and `NaN` inputs bypass JS `>` checks in `invariants.ts`. |
| **Toxicity protection** | **CONDITIONAL** | Label-free enforcement & `29/29` parity verified, **but** single-fill `telemetryStale` freezes all 6 symbols globally, peer basket ignores `2Y`–`15Y` DV01 dispersion, and `strategy_bench.py` still uses raw un-normalized markout. |
| **Infrastructure** | **BLOCKED** | `P0-003: BLOCKED — REAL REDIS VERIFICATION NOT EXECUTED` (`docker`, `make`, `redis-server` missing on Windows host). |
| **Security** | **FAIL** | `AEGIS_ADMIN_TOKEN` defaults to open access (`true`), `/api/policy/config`, `/api/chaos`, `/api/shock`, `/api/trades`, and Python `/api/policy` / `/api/reset` lack auth, and CORS is wildcard (`*`). |
| **Tournament compatibility** | **UNVERIFIED** | `AegisMMStrategy` exists in-process only; no external `/api/agent/*` protocol or official Yubi tournament specification is present. |
| **Performance** | **CONDITIONAL** | `engine_runs FOR UPDATE` + 6-row `positions` lock caps 50-way multi-asset load at `87.24 verdicts/sec` (`p99 = 1528 ms`); parallel `PGlite` hit a `30.5s > 30s` timeout under CPU load (`1/40` failed in `task-1579`, `40/40` standalone in `task-1593`). |

---

## 2. Scope & Read-Only Confirmation

- Zero application source files, test files, fixtures, SQL schemas/migrations, configs (`aegis.env`, `instruments.json`), lockfiles, or Git state were modified during Phase 1.5.
- Only this audit report (`docs/audit/PHASE_1_5_INDEPENDENT_REVIEW.md`) was written.

---

## 3. Files and Functions Inspected

- **Gateway (`src/gateway/src/`):** `index.ts` (`main`), `gateway.ts` (`AegisGateway`, `connectRedis`, `processStreamMessages`, `reclaimPendingEntries`, `connectToQuantCore`, `submitFillAtomic`, `executeLockedFillTransaction`, `processTickEnvelope`, `checkMarkToMarketDrawdown`, `sendPolicyFeedback`, `isAuthorizedOperator`, `registerRoutes`), `invariants.ts` (`InvariantValidator.evaluateFill`), `regret.ts` (`computeMarkoutBps`, `computePeerMarketMoveBps`, `RegretTracker`), `types.ts`, `config.ts`, `db/client.ts`, `db/schema.sql`, `migrations/001`–`003`.
- **Quant Core (`src/quant-engine/app/`):** `main.py` (`/api/policy`, `/api/reset`, `/api/chaos`, `/ws/stream`), `engine.py` (`apply_policy_feedback`, `step_once`), `invariant_port.py` (`evaluate_fill_python_port`), `strategy.py`, `strategy_bench.py` (`run_episode` markout loop), `quoter.py`, `bond_analytics.py`.
- **Tests, Infra & Docs:** `tests/invariants/test_p0_kill_switch_feedback.ts`, `tests/invariants/test_p0_toxicity.ts`, `tests/invariants/test_idempotency.ts`, `tests/unit/test_gateway_parity.py`, `scripts/export_golden_vectors.mjs`, `docker-compose.yml`, `Dockerfile`, `Makefile`, `.github/workflows/ci.yml`, `README.md`, `SUBMISSION.md`, `bench/RESULTS.md`, `docs/audit/PHASE_0_BASELINE_REPORT.md`, `docs/audit/PHASE_1_REMEDIATION_REPORT.md`.

---

## 4. P0-001 Independent Findings (Kill-Switch Durability & Delivery)

### A. Transaction Correctness (`IMPLEMENTED AND INDEPENDENTLY VERIFIED` for intra-process DB tx)
- **External `POST /api/trades` path (`gateway.ts#L503-L873`, `#L1472-L1480`):** Inside `db.withTransaction`, `executeLockedFillTransaction` acquires `SELECT ... FOR UPDATE` on `engine_runs` (`#L535-L539`) and sorted `positions` (`#L546-L550`), checks `order_verdicts` (`#L582-L587`), evaluates invariants (`#L611-L623`), inserts violations (`#L626-L628`), updates `engine_runs SET status='LOCKED', halted=TRUE` (`#L631-L640`), inserts rejected `order_verdicts` (`#L644-L649`), and returns **only after `COMMIT`**. Post-commit (`#L805-L850`), `submitFillAtomic` updates `this.halted = true`, `this.dbLocked = true`, awaits `sendPolicyFeedback(..., { syncHttpFallback: true, forceHttpRetry: true })`, and broadcasts `TICK_UPDATE`. On SQL exception/rollback, lines `#805+` are skipped (`test_p0_kill_switch_feedback.ts` `4/4` passes).
- **Mark-to-market drawdown path (`gateway.ts#L1057-L1107`):** Now commits `UPDATE engine_runs ... status='LOCKED', halted=TRUE` (`#L1085-L1094`) **before** setting `this.halted = true`, `this.dbLocked = true` (`#L1096-L1098`) and dispatching `sendPolicyFeedback`.
- **Concurrent halt submissions (`gateway.ts#L535-L649`):** Serialized via `pg.Pool` row locks (`postgres`) or `commitQueue` (`pglite`). Subsequent/concurrent fills observe `runHalted === true` and commit `0` accepted trades (`KILL_SWITCH_ACTIVE`).

### B. Process Crash & Durable Delivery (`CONFIRMED DEFECT: P15-P0-001`)
Investigated crash sequence (`Postgres commits LOCKED -> Gateway crashes pre-feedback -> Gateway restarts -> Python reconnects`):
1. **RAM-only retry state:** `policyFeedbackPendingRetry`, `pendingFeedbackRejectedIds`, `feedbackAttempts`, `feedbackFailures`, `halted`, `dbLocked`, and `runId` exist strictly in instance fields (`gateway.ts#L106-L116`).
2. **No outbox table or restart recovery:** `schema.sql` and `migrations/001`–`003` have **zero** outbox / pending-feedback columns or tables. On restart, `src/gateway/src/index.ts#L20` unconditionally runs `await gateway.initializeRun()` (`gateway.ts#L221-L259`), generating a **new `runId = uuidv4()`** with `status='RUNNING', halted=FALSE`.
3. **Python stays un-halted:** Gateway never inspects prior `LOCKED` runs from PostgreSQL and never replays pending `POLICY_FEEDBACK`; Python reconnects to `/ws/stream` with its own un-halted state intact.
4. **WS reconnect blind spot:** Even without a Gateway restart, `connectToQuantCore()` (`gateway.ts#L462-L497`) defines no `ws.on('open')` callback to push `POLICY_FEEDBACK` upon WebSocket reconnection (relay depends on subsequent incoming ticks if any arrive).
5. **Multi-instance unsafe:** Multiple Gateway processes create distinct `runId`s and hold isolated in-memory caches (`positions`, `regret`, `pendingFeedbackRejectedIds`), with no distributed coordination for durable feedback.

### C. Feedback Failure & `D`. Reset Authorization (`PARTIALLY IMPLEMENTED / SECURITY GAP`)
- Failed WS + Redis + HTTP delivery (`gateway.ts#L1320-L1379`) correctly logs an error, sets `policyFeedbackPendingRetry = true`, and returns `feedbackDelivered: false` without clearing halt. However, `this.lastHttpFeedbackAttemptMs` (`500ms` coalesce `#L1339-L1340`) only gates non-forced retries, and WS reconnect (`#L462`) lacks proactive flush.
- Reset gating: `POST /api/kill-switch/toggle` returns `409` on `MAX_DRAWDOWN_KILL_SWITCH` without `authorize_reset=true` (`#L1550-L1556`), and checks `isAuthorizedOperator()` (`#L1544`, `#L1582`), **but** when `AEGIS_ADMIN_TOKEN` is unset (the default), `isAuthorizedOperator()` returns **`true` for every caller** (`#L1444`).

---

## 5. P0-002 Independent Findings (Toxicity Model & Market Normalization)

### A. Counterparty-Independent Enforcement & Cross-Language Discrepancy
- **Gateway Enforcement (`IMPLEMENTED AND INDEPENDENTLY VERIFIED`):** `invariants.ts#L299-L344` and `invariant_port.py#L207-L226` no longer check `counterparty_type === 'PREDATOR'`. `PREDATOR`, `NOISE_FLOW`, `UNKNOWN_BOT`, `""`, `undefined`, and unlabelled fills face identical blocking when `rollingToxicFillRate >= 0.45` (`!isRiskReducing`), while risk-reducing unwinds pass (`29/29` golden vectors + `test_max_toxic_fill_rate_is_label_free_and_matches_ts_gateway`).
- **Classification Parity Gap (`CONFIRMED IMPLEMENTATION BUG`):** `RegretTracker` (`src/gateway/src/regret.ts`) implements peer-adjusted `+500ms`/`+1000ms` toxicity classification in TypeScript, whereas Python's benchmark evaluator (`src/quant-engine/app/strategy_bench.py#L321-L328`) still classifies toxicity via **un-normalized single-bond 5-tick `true_fv` return (`move_bps < -1.5`)** with zero peer normalization, zero `+1000ms` noise filtering, and zero `overdueUnsettledCount` staleness tracking.

### B. Markout Mathematics & Units (`PARTIALLY CONSISTENT`)
- `computeMarkoutBps` (`regret.ts#L26-L33`) computes **price return in basis points** (`((futureMid - fillPrice) / fillPrice) * 10000` for `BUY`; opposite sign for `SELL`), consistent with `toxicMarkoutThresholdBps = 1.5 bps` (also price-return bps). It is **not** a yield-bps calculation.
- Peer return (`computePeerMarketMoveBps`, `#L35-L50`) computes price-return bps across `sym !== symbol` (`((curr - base) / base) * 10000`) — dimensionally identical (price bps - price bps), though financially heterogeneous across durations.
- Rounding: `toFixed(4)` on `computeMarkoutBps` and `toxicFillRate` (`#L266`) introduces at most `±0.00005` (`0.005%`) rounding around `0.25` / `0.45`.

### C. Peer Normalization Quality (`STATISTICAL / MODEL LIMITATION`)
- `instruments.json` mixes tenors from `2Y` (`GOVT-2Y`, unit DV01 `~0.019`) to `10Y` (`GOVT-10Y`, `~0.0705`) and `15Y` (`INFRA-15Y`, higher duration). Under a uniform parallel `+10 bps` yield shock across all bonds, short bonds drop `~19 bps` in price while `15Y` bonds drop `~95+ bps`. Equal-weighted arithmetic mean of peer price returns (`~-55 bps`) **under-adjusts long-dated bonds by `~40 bps` (causing false-positive toxic classifications during broad parallel curve moves)** and **over-adjusts `2Y` bonds**.
- Additionally, `regretPnl500` (`#L138-L142`) records raw unadjusted loss rather than market-adjusted regret and is not revised if `+1000ms` clears `is_toxic_fill`.

### D. Classification Lifecycle & Window Bugs (`CONFIRMED IMPLEMENTATION BUGS`)
- **Window sort/eviction order bug (`regret.ts#L240-L245`):** `this.pending` iterates in oldest-first `Map` insertion order, while `this.recentSettled` stores newest-first via `unshift()` (`#L208`). Concatenating `[...pendingWith500, ...this.recentSettled].slice(0, 30)` puts older pending items ahead of newer entries when total `> 30` instead of sorting by `fillTsMs DESC`.
- **No timeout eviction in `this.pending`:** Probes missing `mid1000` (e.g., halted/illiquid symbol) remain in `this.pending` forever, distorting window composition and leak risk.
- **`+1000ms` asymmetry (`#L160-L170`):** `+1000ms` clears `+500ms` toxicity only within `(-3.0, -1.5)` bps if `excess1000Bps >= 0`, but upgrades clean `+500ms` fills to `isToxic = true` whenever `excess1000Bps < -1.5` bps while `markout_500ms_bps` telemetry still drives UI attribution.

### E. Fail-Closed Telemetry & Single-Observation Freeze (`CONFIRMED IMPLEMENTATION BUG: P15-P1-005`)
- Look at `regret.ts#L247-L249`:
  ```ts
  const telemetryStale =
    (overdueUnsettledCount > 0 && with500.length === 0) ||
    overdueUnsettledCount >= minSamples;
  ```
  - **Confirmed single-observation portfolio freeze:** If `with500.length === 0` (startup) and **1 single fill** lacks mid updates for `>= 1500ms`, `overdueUnsettledCount = 1` sets `telemetryStale = true`. Because `InvariantValidator` checks `telemetryStale` globally without scoping by symbol or clearing orphaned probes (`this.pending` never purges timed-out probes!), **all non-risk-reducing orders on all 6 bonds freeze permanently (`MAX_TOXIC_FILL_RATE`, `2.6x`)**.
  - Meanwhile, numeric `NaN` in `fill.quote_age_ms`, `fill.quantity`, or `fill.fill_price` bypasses `invariants.ts` `>` comparisons (`NaN > threshold === false`, `P15-P0-002`).

---

## 6. P0-003 Infrastructure Status

**`P0-003: BLOCKED — REAL REDIS VERIFICATION NOT EXECUTED`**

- **Host Evidence:** `docker: MISSING`, `make: MISSING`, `redis-server: MISSING` (`Node v22.13.1`, `Python 3.10.11`, `PostgreSQL 18.1` present).
- **Code Observations on Redis Paths (`Implemented, Not Independently Verified Against Live Redis`):**
  - `gateway.ts#L261-L460`: `xgroup('CREATE', ..., 'MKSTREAM')`, `xreadgroup`, `processStreamMessages` (`xack` after `processTickEnvelope`), `reclaimPendingEntries` (`xautoclaim`), and DLQ `xadd` are implemented, **but**:
    1. `streamDeliveryCounts` (`#L290`) has no size cap if messages fail below `maxDeliveries` repeatedly across reconnects (`P2-005`).
    2. `reclaimPendingEntries` (`#L376`) hardcodes start ID `'0-0'` every cycle instead of advancing `nextStartId` if `> 20` entries are stuck.
  - `test_idempotency.ts#L106` & `test_hardening.ts`: executed **only** `SimulatedRedisStream` when `REDIS_URL=""`.
- **Reproducible Verification Procedure (requires Linux / Docker / Redis host):**
  1. `time make run` (verify Postgres 16, Redis 7, Quant 8001, Gateway 8090, Dashboard 5173 healthy `<= 180s`).
  2. Verify `XINFO GROUPS aegis:stream:ticks` and `aegis:stream:policy`, live `XLEN`, and `redisStreamActive === true`.
  3. Run `AEGIS_TEST_INFRA=real REDIS_URL=redis://127.0.0.1:6379 npm test` inside `src/gateway` (`test_idempotency.ts (b)` live `c1.disconnect()` pre-`XACK` + `XAUTOCLAIM` recovery + poison message DLQ `XRANGE aegis:stream:ticks:dlq`).
  4. Test Redis outage (`docker compose pause redis`), Gateway crash/restart with `XPENDING > 0`, and unpause reconnection.

---

## 7. Security Audit (`CONFIRMED DEFECT: P15-P0-002 / P1-003`)

| Surface | Auth Check Found | Default Behavior | Finding |
|---|---|---|---|
| `POST /api/kill-switch/toggle`, `POST /api/reset` (`gateway.ts#L1543`, `#L1581`) | Calls `isAuthorizedOperator()` (`#L1443`) | **Allows ALL requests** when `AEGIS_ADMIN_TOKEN` is unset (default in `aegis.env`, `docker-compose.yml`) | **CONFIRMED:** Auth is fail-open by default when unset. |
| `POST /api/policy/config` (`gateway.ts#L1537`) | **NONE** | Any caller can mutate `maxDrawdownPct`, `maxQuoteAgeMs`, `maxNotionalExposure` even if `AEGIS_ADMIN_TOKEN` IS set! | **CONFIRMED CRITICAL:** Unauthenticated runtime policy weakening. |
| `POST /api/chaos`, `POST /api/shock`, `POST /api/trades`, `POST /api/postmortem` (`gateway.ts#L1472-L1630`) | **NONE** | Public/unauthenticated on port `8090` | **CONFIRMED:** Control-plane & trade endpoints unprotected. |
| Python FastAPI `/api/policy`, `/api/reset`, `/api/chaos`, `/api/shock`, `/ws/stream` (`main.py#L69-L120`) | **NONE** | `allow_origins=["*"]`, bound to `0.0.0.0:8001` in Docker | **CONFIRMED:** Unauthenticated caller can clear `engine.policy.halted` on Quant Core directly. |
| CORS & WS (`gateway.ts#L184`, `#L189`) | `app.use(cors())`, unauthenticated WS | Wildcard origins + open read stream | **CONFIRMED:** Broad local/LAN exposure if port mapped. |
| `POST /api/trades` numeric input (`invariants.ts`) | Missing `Number.isFinite` on `fill_price`/`quantity`/`quote_age_ms` | `NaN > threshold` evaluates `false` | **CONFIRMED:** Non-finite payload bypasses JS invariant guards. |
| YAML Secrets (`docker-compose.yml`, `ci.yml`) | Static dev password literals | Version-controlled | **CONFIRMED (`P2-005`):** Parameterize via env. |

*(Intentional public read endpoints: `/api/health`, `/api/snapshot`; mutating admin/policy/chaos/trade/kill-switch routes require strict auth/RBAC outside trusted loopback.)*

---

## 8. Tournament Compatibility Assessment

- **Status:** **`UNVERIFIED`** (`AEGIS-P1-004` CONFIRMED).
- Checked `SUBMISSION.md`, `README.md`, `src/quant-engine/app/main.py`, `src/quant-engine/app/strategy.py`, and `src/gateway/src/gateway.ts`:
  - `AegisMMStrategy` provides an in-process Python interface (`on_market_data`, `quote`, `on_fill`), **but** no external HTTP/WS tournament endpoints (`/api/agent/*`) exist, and no official Yubi tournament specification is in the repository.
  - The current runtime loops exclusively against internal `MarketSimulator` + `AdversarialPredator` (`engine.py`) and must **not** be confused with Yubi's live competition environment.
- **Exact External Specifications Needed from Yubi:** (1) transport protocol (REST polling vs WebSocket vs gRPC vs FIX), (2) auth/agent registration credentials, (3) market-data tick & L2 order-book JSON schema, (4) quote submission / cancel / rate-limit schema, (5) fill/execution notification payload & timing semantics, (6) tournament instrument universe/day-count/bond terms, and (7) scoring, uptime, and drawdown disqualification rules.

---

## 9. Performance & Remaining Defect Register

| ID | Sev | Status | Affected File & Line | Evidence & Impact | Blocks Prod / Tournament? | Recommended Direction |
|---|---|---|---|---|---|---|
| **P15-P0-001** | **P0** | **CONFIRMED** | `src/gateway/src/index.ts#L20`, `gateway.ts#L112-L116`, `#L221`, `#L462` | `halted`, `policyFeedbackPendingRetry`, `pendingFeedbackRejectedIds` are RAM-only; restart calls `initializeRun()` -> new `RUNNING` `runId`, losing pending kill-switch delivery; WS `open` doesn't replay feedback. | **YES (Prod & Live Execution)** | Persist durable outbox rows in PostgreSQL + recover locked runs on boot + emit feedback on WS `open`. |
| **P15-P0-002** | **P0** | **CONFIRMED** | `src/gateway/src/gateway.ts#L1443`, `#L1537`, `src/gateway/src/invariants.ts#L172-L280`, `main.py#L84` | `/api/policy/config` unauthenticated (allows runtime cap/drawdown relaxation); `AEGIS_ADMIN_TOKEN` unset -> open admin access; `NaN` in `fill_price`/`quantity`/`quote_age_ms` bypasses `>` checks. | **YES (Prod & Security)** | Fail-closed `Number.isFinite` input validation; guard all mutating admin/policy/chaos routes with mandatory auth (or localhost bind when configured). |
| **AEGIS-P0-003** | **P0** | **BLOCKED** | `docker-compose.yml`, `Makefile`, `gateway.ts#L261-L460`, `test_idempotency.ts#L106` | Host lacks `docker`, `make`, `redis-server`; live Redis `XAUTOCLAIM`/DLQ & Compose `< 3 min` boot never verified locally. | **YES (Prod & Submission)** | Execute full CI/Docker + Redis 10-step runbook in Linux/Docker environment. |
| **P15-P1-005** | **P1** | **CONFIRMED** | `src/gateway/src/regret.ts#L247-L249`, `#L103-L214`, `#L240-L245` | `overdueUnsettledCount > 0 && with500.length === 0` lets **1** missing markout permanently freeze all 6 bonds; `pending` probes never expire; mixed `pending`/`recentSettled` slice ordering. | **YES (Prod & Tournament)** | Scope staleness cleanly with expiry/per-symbol handling & sort rolling window by `fillTsMs DESC` without breaking fail-closed behavior. |
| **P15-P1-006** | **P1** | **CONFIRMED** | `src/quant-engine/app/strategy_bench.py#L321-L328` vs `regret.ts#L124-L170` | Python benchmark still uses raw single-bond markout instead of `RegretTracker`'s market-normalized + `+1000ms` persistence rules; `regret.ts` unweighted peer basket mis-scales `2Y` vs `15Y` parallel shifts. | **YES (Quant Parity & Tournament)** | Align classification logic & upgrade peer benchmark to DV01-/duration-normalized yield-space markout. |
| **AEGIS-P1-002** | **P1** | **CONFIRMED** | `src/gateway/src/gateway.ts#L535-L550`, `bench/RESULTS.md#L195-L214` | Single-row `engine_runs FOR UPDATE` + 6-row `positions` lock caps 50-way load at `87.24 verdicts/sec` (`p99 = 1528 ms`). | **Production scale (10x)** | Per-symbol row locks with partitioned notional budget slices. |
| **AEGIS-P1-003** | **P1** | **CONFIRMED** | `SUBMISSION.md`, root (`NO_GIT_REPO`) | No `.git` repo/commit SHA; `SUBMISSION.md` has placeholders, missing Section 3 (`User Interface Design`), and stale v1 test counts (`11/11`, `5/5`). | **YES (Submission Mandate)** | Initialize Git, rewrite `SUBMISSION.md` (`<= 800` words, 8 sections), freeze SHA pre-cutoff. |
| **AEGIS-P1-004** | **P1** | **CONFIRMED** | `src/quant-engine/app/main.py`, `app/strategy.py` | No external HTTP/WS tournament endpoints (`/api/agent/*`); simulator-only loop. | **YES (Tournament)** | Add tournament adapter endpoints once Yubi protocol spec is confirmed. |
| **AEGIS-P2-001** | **P2** | **CONFIRMED** | `Dockerfile#L17-L26`, `gateway.ts` | Root container copies `dashboard/dist`, but `gateway.ts` serves no static assets (`GET /` returns 404). | Root container only | Add conditional static SPA serving or remove misleading stage. |
| **AEGIS-P2-002** | **P2** | **CONFIRMED** | `instruments.json`, `bond_analytics.py#L20`, `bond_math.ts#L16` | `day_count` (`ACT/ACT`, `ACT/365`, `30/360`) hashed in config but unused in bond pricing/YTM math. | Non-par / odd-period bonds | Implement explicit day-count year-fraction helper in Python & TS. |
| **AEGIS-P2-003** | **P2** | **CONFIRMED** | `gateway.ts#L1460`, `#L1527-L1535` | `/api/shock` has no HTTP fallback if `quantWs` is down; `/api/health` omits `redisStreamActive` from `quantConnected`. | Redis-only UI control | Mirror `/api/chaos` HTTP fallback and `buildSnapshot().quantConnected`. |
| **AEGIS-P2-004** | **P2** | **CONFIRMED** | `Dv01GaugePanel.tsx#L16`, `ToxicityHeatmap.tsx#L4` | Hardcoded 4-symbol arrays omit `GOVT-2Y` and `INFRA-15Y` from UI panels. | No (backend intact) | Derive symbols dynamically from snapshot keys. |
| **AEGIS-P2-005** | **P2** | **CONFIRMED** | `docker-compose.yml`, `ci.yml`, `gateway.ts#L290`, `#L376` | Static dev DB credentials in YAML; unbounded `streamDeliveryCounts`; `xautoclaim` cursor hardcoded `'0-0'`. | Long-running streams / CI | Parameterize YAML passwords; bound delivery map; track `nextStartId`. |
| **AEGIS-P3-001..003** | **P3** | **CONFIRMED** | `market_sim.py#L11-L60`, `postmortem.py` + `App.tsx#L199`, `bench/throwaway_narrow_lock.json` | `DEFAULT_INSTRUMENTS` has 4 bonds; `"AI Post-Mortem"` button calls rule templates; leftover throwaway JSON file. | No | Sync fallback list, clarify button label, remove scratch JSON. |

---

## 10. Test Execution Evidence (Executed Independently in Phase 1.5)

| # | Command & Working Directory | Environment | Result | Details |
|---|---|---|---|---|
| 1 | `cd src/quant-engine && .\.venv\Scripts\mypy.exe --strict app` (`task-1578`) | Python `3.10.11`, `mypy 1.13.0` | **PASSED (`0`)** | `Success: no issues found in 15 source files` |
| 2 | `cd src/quant-engine && .\.venv\Scripts\pytest.exe -c pyproject.toml -v` (`task-1578`) | Python `3.10.11`, `pytest 8.3.4`, `Node v22.13.1` subprocess | **PASSED (`0`)** | `17 passed in 229.41s` (`29/29` golden vectors + mutation + 5x2 E2E parity + label-free parity + quant + jump + chaos) |
| 3 | `cd src/gateway && npm run build; npx vitest run; cd ../dashboard && npx tsc --noEmit` *(run concurrently with #1 & #4)* (`task-1579`) | Node `v22.13.1`, `PGlite 0.2.17`, `SimulatedRedisStream` | **FAILED (`1/40` Vitest)** | `BUILD=0`, `DASH_TSC=0`; Vitest `11 files passed, 1 failed (39 passed, 1 timed out)`: `test_p0_kill_switch_feedback.ts` test #1 timed out (`30507ms > 30000ms`) due to parallel WASM `PGlite` CPU contention (`test_flash_crash` also `28595ms`). |
| 4 | `node "...\scratch\run_pg18_phase0_tests.mjs"` (`AEGIS_TEST_INFRA=real`, port `55433`, ephemeral cluster removed in `finally`) (`task-1580`) | **Live PostgreSQL 18.1**, `REDIS_URL=""` (`SimulatedRedisStream`) | **PASSED (`0`)** | `Test Files 12 passed (12)`, `Tests 40 passed (40)` in `59.70s` (`test_p0_kill_switch_feedback.ts` `3728ms`). |
| 5 | `cd src/gateway && npx vitest run` *(standalone re-run without concurrent suites)* (`task-1593`) | Node `v22.13.1`, `PGlite 0.2.17`, `SimulatedRedisStream` | **PASSED (`0`)** | `Test Files 12 passed (12)`, `Tests 40 passed (40)` in `54.57s` (`test_p0_kill_switch_feedback.ts` #1 `25324ms` — tight `< 5s` margin under `30s` cap). |
| 6 | Docker Compose (`make run` / `make demo`) & Live Redis (`XAUTOCLAIM`) | Host OS | **BLOCKED** | Not executed (`docker`, `make`, `redis-server` missing). |

---

## 11 & 12. Confirmed Defects Summary & Blocked Verification Items

- **Newly Confirmed / Escalated Defects in Phase 1.5:**
  - `P15-P0-001` (Missing durable outbox / restart recovery / WS-open feedback sync)
  - `P15-P0-002` (Unauthenticated `/api/policy/config` + fail-open `AEGIS_ADMIN_TOKEN` default + `NaN` invariant bypass)
  - `P15-P1-005` (Single-observation `telemetryStale` global deadlock + unbounded `pending` + mixed window sort)
  - `P15-P1-006` (Python benchmark markout classifier drift vs TS `RegretTracker` + duration-unweighted peer normalization limitation)
  - Parallel `PGlite` timeout fragility (`30507ms > 30000ms` in `task-1579`).
- **Blocked Items:** `AEGIS-P0-003` (`docker compose` cold boot `< 3 min`, live `redis:7.4.1-alpine` `XAUTOCLAIM`/DLQ/disconnect recovery), and `AEGIS-P1-004` external tournament certification (`UNVERIFIED` pending Yubi specification).

---

## 13 & 14. Production & Tournament Readiness Assessment

- **Production Readiness:** **NOT READY** (`P15-P0-001`, `P15-P0-002`, `P15-P1-005`, `AEGIS-P0-003`, `AEGIS-P1-002`).
- **Tournament Readiness:** **UNVERIFIED / NOT READY** (`AEGIS-P1-004`, `P15-P1-005` single-missing-tick deadlock risk on illiquid feeds, `P15-P1-006` duration-unweighted peer normalization, plus stale `SUBMISSION.md` & missing `.git` commit).

---

## 15. Recommended Order of Remediation (Await Authorization)

1. **Fix `P15-P0-001` (Durable Lock Recovery & Outbox):** Persist pending `POLICY_FEEDBACK` events / locked run state recovery in PostgreSQL on startup, flush on WS `open`, and handle multi-instance safety.
2. **Fix `P15-P0-002` (Input Validation & Control-Plane Auth):** Enforce `Number.isFinite` fail-closed guards on `fill_price`/`quantity`/`quote_age_ms` in `invariants.ts` + `invariant_port.py`; protect `/api/policy/config`, `/api/chaos`, `/api/shock`, `/api/reset`, `/api/kill-switch/toggle`, and Python `/api/policy`/`/api/reset` cleanly.
3. **Fix `P15-P1-005` & `P15-P1-006` (Telemetry Stale Semantics & Normalization Parity):** Remove the 1-fill global freeze trap, add timeout expiration/cleanup on `this.pending`, sort rolling window strictly by `fillTsMs DESC`, align `strategy_bench.py` with `RegretTracker`, and consider DV01-weighted yield-space normalization.
4. **Verify `AEGIS-P0-003` (Docker + Real Redis):** Execute the 12-scenario real Redis + Docker Compose suite on CI / Linux Docker host.
5. **Resolve `P1`–`P2` Submission & UI Backlog (`P1-002`, `P1-003`, `P1-004`, `P2-001`–`005`):** Update UI 6-asset panels, fix root `Dockerfile` static UI serving & `/api/shock` fallback, implement `day_count` math, shard Postgres locks if needed, expose tournament adapter once Yubi protocol arrives, rewrite `SUBMISSION.md`, and initialize Git pre-deadline.

---

## 16. Phase 1.6 Re-Verification & Acceptance Addendum (2026-12-06)

*(Historical Phase 1.5 outcome `C. PHASE 1 REJECTED` above is preserved verbatim as the pre-1.6 audit record.)*

Following Phase 1.6 implementation (`docs/audit/PHASE_1_6_REMEDIATION_REPORT.md`), all four Phase 1.5 critical findings (`P15-P0-001`, `P15-P0-002`, `P15-P1-005`, `P15-P1-006`) were remediated and independently verified post-edit:

- **Re-Audit Gate Outcome:** **`A. PHASE 1 ACCEPTED`** *(Software / PostgreSQL 18.1; `AEGIS-P0-003` real Redis & Docker Compose cold-start remains `BLOCKED` on this Windows host and `AEGIS-P1-004` remains `UNVERIFIED` outside Phase 1 scope)*.
- **Post-Edit Evidence:**
  - `src/gateway`: `npm run build` exit `0`; `npx vitest run` (`PGlite`): `12/12` files, `43/43` tests pass in `19.22s`; `AEGIS_TEST_INFRA=real` (live PostgreSQL `18.1`, ephemeral cluster `55433`, `REDIS_URL=""`): `12/12` files, `43/43` tests pass in `17.30s` (`PG18_VITEST_EXIT=0`).
  - `src/dashboard`: `npx tsc --noEmit` exit `0`.
  - `src/quant-engine`: `mypy --strict app` (`16` files) exit `0`; `pytest -c pyproject.toml -v` (`23/23` tests pass in `47.14s`, including `34/34` golden vectors, `5x2` E2E parity, `test_toxicity_parity.py`, `test_quant_core.py` auth & monotonic halt latch).
