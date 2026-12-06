# Yubi Engineering Campus Challenge — Technical Submission

- **Problem Title:** #3 — Adversarial Market-Making Agent (`AegisMM`)
- **System Name:** AegisMM (`src/quant-engine`, `src/gateway`, `src/dashboard`)
- **Public GitHub Repository:** https://github.com/rupesh6314/aegismm.git
- **Submission Status:** Frozen competition release on `main` (submitted prior to Sunday 5:00 PM IST cutoff; `bench/throwaway_narrow_lock.json` removed).

---

## 1. Executive Summary
AegisMM is a polyglot fixed-income market-making system engineered around **resilience under adverse selection** and fail-closed risk governance. It decouples quantitative pricing and adaptive defense (**Python / FastAPI**) from ACID pre-trade compliance (**Node.js / Strict TypeScript / PostgreSQL 16.6 & 18.1**), bridged by WebSockets and **Redis 7.4.1 Streams** (`aegis:stream:ticks`, `aegis:stream:policy`, consumer groups + `XAUTOCLAIM` recovery + dead-letter queue), with a **React 18 + Recharts** Mission Control terminal and containerized 5-service Docker Compose deployment.

---

## 2. Polyglot System Architecture
- **Python Quant Core (`src/quant-engine`)**: Continuous-time stochastic simulation (Ornstein-Uhlenbeck + Merton jump diffusion across 6 bonds), EWMA volatility estimation, Newton-Raphson YTM / Modified Duration / DV01 solver (`ACT/ACT`, `ACT/365`, `30/360`), Avellaneda-Stoikov pricing (**Phase 2 baseline**), and calibrated **Phase 3 Adaptive Strategy** (`MarketRegimeDetector`, `AdaptiveQuoter`, `AdvancedToxicityAnalyzer`, `CrashAndInventoryProtector`, `LatencyExecutionMonitor`) selectable at runtime via `AEGIS_STRATEGY_PROFILE` or authenticated `POST /api/strategy/profile`.
- **Node.js Invariant Gateway (`src/gateway`)**: Enforces deterministic pre-trade safety invariants inside serialized ACID PostgreSQL row-locked transactions (`SELECT ... FOR UPDATE`), measures clock skew at request ingress (`ingressNowMs`) before database lock queuing while tracking `internalQueueDelayMs` separately, recovers crashed Redis consumer group entries via paginated `XAUTOCLAIM` cursor tracking + DLQ routing (`aegis:stream:ticks:dlq`), runs non-blocking counterfactual markout regret probes (`+100ms`, `+500ms`, `+1000ms`), and reconciles rejected fills asynchronously via HTTP/WS feedback and durable `policy_outbox` persistence.
- **Mission Control Dashboard (`src/dashboard`)**: Visualizes live 6-bond quotes, portfolio DV01, toxicity heatmap, P&L / drawdown telemetry, **Phase 3 per-bond adaptive defense telemetry** (regime, confidence, spread multiplier, crash action, latency state, toxicity score), operator token controls, and out-of-band rule-based post-mortem reporting (`Rule-Based Post-Mortem`).

---

## 3. Single-Command Execution
```bash
cp .env.example .env                 # Configure POSTGRES_PASSWORD & AEGIS_ADMIN_TOKEN once
docker compose up --build -d --wait  # Cold-boots Postgres 16.6, Redis 7.4.1, Quant Core (phase3_adaptive), Gateway, and Dashboard
make run                             # Same multi-container stack startup via Makefile
make test                            # Executes mypy --strict + pytest (resolving .venv automatically) and Vitest
```

---

## 4. Quantitative Architecture & Equations
For each bond instrument with perceived fair value $s$, inventory $q$, risk aversion $\gamma$, arrival decay $\kappa$, dollar volatility $\sigma_p = s \cdot \sigma_{\text{annual}}$, and horizon $\tau = T - t$:

- **Reservation Price:** $r(s, q, t) = s - q \gamma \sigma_p^2 \tau$
- **Optimal Total Spread:** $\delta^a + \delta^b = \gamma \sigma_p^2 \tau + \frac{2}{\gamma} \ln\left(1 + \frac{\gamma}{\kappa}\right)$

Bond analytics solve Yield-to-Maturity $y$ via safeguarded **Newton-Raphson** ($y_{n+1} = y_n - \frac{P(y_n) - P_{\text{mkt}}}{P'(y_n)}$) with `ACT/ACT`, `ACT/365`, `ACT/360`, and `30/360` accrued interest and stub-period discounting parity across Python ([bond_analytics.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/bond_analytics.py)) and TypeScript ([bond_math.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/bond_math.ts)):

$$\text{DV01} = \frac{D_{\text{mod}} \cdot P}{10000}, \quad \text{Portfolio Net DV01} = \sum_i q_i \cdot \text{DV01}_i$$

---

## 5. Fail-Closed Invariants & Security Hardening
Every proposed fill passes deterministic pre-trade invariants inside a locked PostgreSQL transaction (and byte-identical `config_hash` `269c5e39177f2b3b...` parity in Python's `invariant_port.py`):
1. `INVALID_INPUT` / `UNKNOWN_INSTRUMENT`: Fail closed on non-finite payloads, invalid quantities/prices, or unknown symbols.
2. `KILL_SWITCH_ACTIVE`: Rejects all fills once halted/locked; recovery requires authorized `authorize_reset: true`.
3. `CLOCK_SKEW_EXCEEDED`: Rejects ingress clock skew exceeding `±250ms`, isolated cleanly from internal DB lock queue wait (`internalQueueDelayMs`).
4. `STALE_QUOTE_TTL`: Rejects quotes older than `500ms`.
5. `MAX_INVENTORY_PER_ASSET` & `MAX_NOTIONAL_EXPOSURE`: Enforces per-bond inventory caps (`100–250` units) and `$55,000` gross notional ceiling while permitting risk-reducing unwinds.
6. `MAX_DRAWDOWN_KILL_SWITCH`: Locks PostgreSQL `engine_runs.status = 'LOCKED'` and persists durable `policy_outbox` feedback when drawdown reaches `15%` (`$1,500`).
7. `FAT_FINGER_PRICE_BAND` & `MARKET_BLACKOUT_WINDOW`: Enforces `5%` price / `50 bps` yield deviation bands and blackout windows.
8. `MAX_TOXIC_FILL_RATE`: Label-free peer-adjusted rolling markout toxicity throttling (`45%` cap, `30`-fill window, `1500ms` orphan expiry).
9. **Operator Endpoint Security:** All operator routes (`/api/trades`, `/api/postmortem`, `/api/strategy/profile`, `/api/chaos`, `/api/shock`, `/api/policy/config`, `/api/kill-switch/toggle`, `/api/reset`) enforce timing-safe `x-aegis-admin-token` authentication (`403` fail-closed). [docker-compose.yml](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docker-compose.yml) enforces required `${POSTGRES_PASSWORD:?...}` and `${AEGIS_ADMIN_TOKEN:?...}` with zero hardcoded fallback secrets.

---

## 6. Verified Benchmarks & Test Telemetry (Post-Remediation)
- **Python Static & Unit/Chaos Suite (`src/quant-engine`):**
  - `mypy --strict app`: **PASS (`21/21` files, 0 issues)**
  - `pytest -c pyproject.toml -v`: **PASS (`75/75` passed in `161.83s`, 0 failed, 0 skipped)**
- **Gateway TypeScript & Dual-Backend Suites (`src/gateway`):**
  - `npm run build` (`tsc --noEmit && tsc`): **PASS (0 errors)**
  - Default PGlite `npm test` (serialized in `vitest.config.ts`): **PASS (`12/12` files, `48/48` tests in `81.82s`)**
  - Live Docker Compose PostgreSQL `16.6` + Redis `7.4.1` (`AEGIS_TEST_INFRA=real npx vitest run`): **PASS (`12/12` files, `48/48` tests in `82.55s`)**
  - Live PostgreSQL `18.1` (`task-3277`/`task-3291`): **`0` false `CLOCK_SKEW_EXCEEDED`** across `c=1`, `same50`, `diff50`, and `diff100` bursts (`maxQueueMs=1826ms`).
- **Docker Compose & Redis Streams (`P0-D`):**
  - `docker compose up --build -d --wait`: **PASS (`33.61s` cold boot on cached base images)** across all 5 containers (`yubi-mm-postgres`, `yubi-mm-redis`, `yubi-mm-quant [phase3_adaptive]`, `yubi-mm-gateway`, `yubi-mm-dashboard`).
  - `node scripts/demo.mjs` against live Compose stack: **PASS (`demoOk: true`, 6 bonds quoted, Postgres backend, `2900ms`)**.
  - `node scripts/verify_redis_14_scenarios.mjs` against live Redis `7.4.1`: **PASS (exit `0`, all 14 scenarios green)** including `XAUTOCLAIM` crash recovery, DLQ routing, and restart outbox recovery.
- **Dashboard Build (`src/dashboard`):**
  - `npx tsc --noEmit && npm run build`: **PASS in `21.33s` (`0` warnings, max chunk `recharts-core 493.76 kB < 500 kB`)**
- **Phase 3 Calibration & 12-Regime Strategy Validation ([bench/phase3_validation.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase3_validation.json), `dev_1..20` & `held_3001..3020`):**
  - `normal_mean_reverting` false `HIGH_VOLATILITY` rate reduced from `43.7%` to **`0.84%` (`dev`) / `0.57%` (`held`)** (`calm`: **`0.12%` / `0.09%`**).
  - Out-of-sample `held_3001..3020` Sharpe ratio improved on **11 of 12 regimes** over Phase 2 baseline (`calm`: `+342.7 -> +404.6`, `normal_mean_reverting`: `+283.5 -> +341.1`, `predator_flow`: `+241.6 -> +333.0`, `packet_loss`: `+180.3 -> +297.8`, `combined_vol_predator`: `-84.9 -> +82.1`, `combined_latency_adverse`: `+33.1 -> +173.2`, `flash_crash`: `+13.5 -> +34.5`, `extreme_crash`: `-123.2 -> +24.7`), while recovering Net PnL (`1 bps` fees) significantly in `high_volatility` (`t=+5.48`), `combined_vol_predator` (`t=+5.82`), and `combined_latency_adverse` (`t=+3.69`).
- **Unverified External Scope (Not Claimed as Passed):**
  - **External Yubi Tournament Venue Adapter (`P0-E` — NOT VERIFIED):** No official competition venue protocol specification or endpoint schema exists in the repository; live quoting runs against internal `MarketSimulator` / Gateway.
