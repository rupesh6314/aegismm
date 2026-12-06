# AegisMM — Final Verification & Regression Test Results

- **Execution Date:** 2026-12-06
- **Host Environment:** Windows (`win32`), Node `v22.13.1`, Python `3.10.11` (`.venv`), Docker Desktop `4.101.0` (`Engine 29.10.1` WSL 2 Linux backend, `Compose v5.8.1`), PostgreSQL `16.6` (Docker) & `18.1` (Windows binary), Redis `7.4.1` (Docker).

---

## 1. Full Final Regression Matrix

| Suite / Command | Scope | Status | Observed Result |
|---|---|---|---|
| `.\.venv\Scripts\mypy.exe --strict app` (`src/quant-engine`) | `21` Python source files | **PASS** | `Success: no issues found in 21 source files` |
| `.\.venv\Scripts\pytest.exe -c pyproject.toml -v` (`src/quant-engine`) | Unit + Parity + Integration + Chaos suites (`tests/unit`, `tests/chaos`) | **PASS** | **`75 passed, 1 warning in 161.83s`** (`0` failed, `0` skipped) |
| `npm run build` (`src/gateway`) | TypeScript `tsc --noEmit && tsc` + SQL assets | **PASS** | Exit `0` |
| `npm test` (`src/gateway`, default serialized PGlite) | All `12` Gateway TS suites | **PASS** | **`12 passed (12)` files, `48 passed (48)` tests in `81.82s`** |
| `docker compose up --build -d --wait` ([docker-compose.yml](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docker-compose.yml)) | Full 5-container stack (`postgres:16.6`, `redis:7.4.1`, `quant-engine [phase3_adaptive]`, `gateway`, `dashboard`) | **PASS** | All 5 containers up & healthy (`strategy_profile: phase3_adaptive` active on boot); `33.61s` cold boot (`task-3401`) |
| `node scripts/demo.mjs` (against live Compose stack) | End-to-end 6-bond streaming + fill + DV01 + PnL smoke demo | **PASS** | `demoOk: true`, `dbBackend: postgres`, `instrumentsQuoted: 6`, `acceptedTrades: 3`, `rejectedTrades: 2`, `netDv01: 0.6293`, `totalPnl: 0.3855`, `halted: false` (`2900ms`) |
| `node scripts/verify_redis_14_scenarios.mjs` (`REDIS_URL=redis://127.0.0.1:6379`) | Live Redis Streams 14-scenario verification (against Compose Redis + Compose Postgres `55432`) | **PASS** | **Exit `0`** — `"ok": true`, all scenarios (`1..14`, consumer crash `XAUTOCLAIM`, duplicate delivery, DLQ routing, outage recovery, multi-consumer partitions, restart + outbox flush) **PASS** |
| `AEGIS_TEST_INFRA=real` `npx vitest run` (`src/gateway`, Compose Postgres `16.6` + Compose Redis `7.4.1`) | All `12` Gateway TS suites against real PostgreSQL + real Redis | **PASS** | **`12 passed (12)` files, `48 passed (48)` tests in `82.55s`** (`VITEST_REAL_EXIT=0`, Gateway unmodified since run) |
| `npx tsc --noEmit && npm run build` (`src/dashboard`) | React 18 / TypeScript / Vite `v6.0.5` bundle | **PASS** | Exit `0` in `21.33s`; `recharts-core 493.76 kB` (`< 500 kB`, zero warnings, Dashboard unmodified since run) |
| Live PG `18.1` Concurrency Skew Diagnostic (`task-3291`, `400` fills/level) | `c=1`, `same50`, `diff50`, `diff100` | **PASS** | `CLOCK_SKEW_EXCEEDED: 0` across all 4 tiers (`c1`: `400 ok`, `same50`: `334 ok / 66 MAX_TOXIC_FILL_RATE`, `diff50`: `400 ok`, `diff100`: `292 ok / 108 MAX_TOXIC_FILL_RATE`, `maxQ=1826ms`) |
| `.\.venv\Scripts\python.exe -u scripts/run_phase3_validation.py` | Paired Phase 2 vs Phase 3 (`20` dev + `20` held × `12` regimes, post-feedback fix) | **PASS** | Wrote [bench/phase3_validation.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase3_validation.json) in `653.94s`; `normal_mean_reverting` false `HIGH_VOLATILITY`: **`0.84%` (`dev`) / `0.57%` (`held`)** |

---

## 2. Phase 3 vs. Phase 2 Statistical Summary (`bench/phase3_validation.json`)

| Regime | Dev HV% | Dev P2 Net1 / Sh | Dev P3 Net1 / Sh | Dev DD (P2→P3) | Held HV% | Held P2 Net1 / Sh | Held P3 Net1 / Sh | Held dNet1 t-stat | Held Tox (P2→P3) |
|---|---:|---:|---:|---|---:|---:|---:|---:|---|
| `calm` | 0.12% | +9.02 / +276.7 | +7.85 / **+352.7** | 3.05 → **1.55** | 0.09% | +9.88 / +342.7 | +8.34 / **+404.6** | -3.201 | 11.43% → **5.58%** |
| `normal_mean_reverting` | 0.84% | +8.41 / +296.0 | +6.24 / **+332.8** | 2.57 → **1.40** | 0.57% | +7.16 / +283.5 | +5.99 / **+341.1** | -1.847 | 21.41% → **14.50%** |
| `high_volatility` | 37.67% | -4.96 / -125.6 | **-0.03 / +45.2** | 4.72 → **1.86** | 37.62% | -4.63 / -123.7 | **-1.05 / +0.3** | **+5.477** | 56.96% → **42.16%** |
| `sudden_price_jumps` | 16.31% | -3.93 / -0.1 | **+7.26 / +17.6** | 48.36 → **28.83** | 14.54% | +10.63 / +24.7 | +6.46 / +18.9 | -0.392 | 32.90% → **24.44%** |
| `flash_crash` | 18.89% | -12.14 / -37.4 | **-5.14 / +17.0** | 32.69 → **20.65** | 19.56% | +3.41 / +13.5 | **+10.75 / +34.5** | +0.652 | 42.36% → **30.84%** |
| `extreme_crash` | 37.54% | +13.51 / -77.9 | -16.65 / -23.6 | 15.96 → 55.15 | 35.77% | -8.52 / -123.2 | **-6.19 / +24.7** | +0.078 | 57.98% → **41.39%** |
| `predator_flow` | 1.24% | +6.35 / +248.8 | +4.86 / **+327.0** | 1.94 → **0.94** | 0.83% | +6.64 / +241.6 | +4.85 / **+333.0** | -2.136 | 26.48% → **21.55%** |
| `noise_flow_only` | 0.12% | +11.93 / +310.3 | +8.79 / **+362.1** | 2.48 → **1.32** | 0.09% | +11.40 / +302.5 | +8.63 / **+362.2** | -3.687 | 6.88% → **2.73%** |
| `high_latency` | 0.02% | +0.07 / -1.8 | **+0.13 / +16.4** | 2.23 → **0.79** | 0.00% | +0.74 / +49.2 | +0.64 / **+65.7** | -0.313 | 18.00% → **7.50%** |
| `packet_loss` | 2.67% | +6.46 / +253.0 | +4.47 / **+310.8** | 2.25 → **0.96** | 2.29% | +4.64 / +180.3 | **+4.79 / +297.8** | +0.185 | 30.25% → **19.88%** |
| `combined_vol_predator` | 32.94% | -4.99 / -93.2 | **-0.88 / +3.8** | 4.94 → **2.18** | 31.22% | -3.60 / -84.9 | **+0.36 / +82.1** | **+5.820** | 54.67% → **36.28%** |
| `combined_latency_adverse` | 16.11% | -0.51 / +56.2 | **+2.03 / +211.8** | 3.11 → **0.76** | 14.59% | -0.83 / +33.1 | **+1.61 / +173.2** | **+3.686** | 41.53% → **26.21%** |
