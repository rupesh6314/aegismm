# AegisMM — Final Verification & Test Execution Log

- **Audit Date:** 2026-12-06
- **Host Environment:** Windows 10/11 (`win32 x64`), Node `v22.13.1`, Python `3.10.11` (`.venv`), PostgreSQL `18.1` (`C:\Program Files\PostgreSQL\18\bin\postgres.exe`). Missing: `docker`, `docker-compose`, `make`, `redis-server`, `.git`.

---

## 1. Automated Test, Type-Check & Build Results (Directly Executed)

| Check / Command | Target / Scope | Outcome | Exact Metrics / Observed Failures |
|---|---|---|---|
| `.\.venv\Scripts\mypy.exe --strict app` (`src/quant-engine`) | `20` Python source files | **PASS** | `Success: no issues found in 20 source files` |
| `.\.venv\Scripts\pytest.exe -c pyproject.toml -v` (`src/quant-engine`) | Unit + Parity + Chaos suites | **PASS** | **`69 passed, 1 warning in 242.68s`** (`0` failed, `0` skipped; Starlette `BlockingPortal` deprecation warning) |
| `npm run build` (`src/gateway`) | TypeScript `tsc --noEmit && tsc` + SQL copies | **PASS** | Exit `0`, zero type/build errors |
| `AEGIS_TEST_INFRA=real` `npx vitest run` (`src/gateway`, PG `18.1` `port 55436`) | Full Gateway integration suite | **PASS** | **`12 passed (12)` files, `44 passed (44)` tests in `36.32s`** |
| `npx vitest run` (`src/gateway`, default parallel PGlite) | Standalone PGlite suite (`task-2640`) | **FAIL** | **`42 passed | 2 failed (44)` in `107.31s`** — timeouts (`>30,000 ms`) in `test_flash_crash.ts` (`37,138 ms`) and `test_p0_kill_switch_feedback.ts` test 1 (`41,024 ms`) |
| `npx vitest run` (`src/gateway`, PGlite under parallel CPU load) | Load contention (`task-2606`) | **FAIL** | **`41 passed | 3 failed (44)` in `107.45s`** — above `2` timeouts plus `test_p0_kill_switch_feedback.ts:184` (`feedbackDelivered: false` under `300ms` HTTP timeout) |
| `npx vitest run --no-file-parallelism` (`src/gateway`, serialized PGlite) | Serialized PGlite suite (`task-2662`) | **PASS** | **`12 passed (12)` files, `44 passed (44)` tests in `94.58s`** |
| `npx tsc --noEmit && npm run build` (`src/dashboard`) | React 18 / Vite 6 frontend | **PASS (With Warning)** | Built `dist/assets/index-D22Fhjd.js 603.51 kB` in `25.78s` (`>500 kB` chunk size warning) |
| `REDIS_URL=redis://127.0.0.1:6379 node scripts/verify_redis_14_scenarios.mjs` | Live Redis Streams 14-scenario gate | **BLOCKED** | Exit `1`: `ECONNREFUSED 127.0.0.1:6379` |

---

## 2. Diagnostic Audit Scripts Executed (Scratch-Isolated)

| Diagnostic Script | Verification Scope | Key Outcome |
|---|---|---|
| `task-2523` (Phase 3B/3C/API/CPU) | 5-seed × 12-regime Phase 3B confusion matrix, all 10 `AdaptiveQuoter` regimes on `INFRA-15Y`, Quant `TestClient` auth & malformed input checks, `2,000`-tick stacked CPU benchmark | Exposed `43.7%` false `HIGH_VOLATILITY` in normal markets; verified `/api/postmortem` unauthenticated (`200`), `/api/chaos` & `/api/shock` fail-closed (`403`), Python port invalid-input rejection, `288 ticks/s` (`p50=2.96ms, p95=6.27ms, p99=12.08ms`) |
| `task-2537` (`audit_pg18_concurrency.mjs`) | Ephemeral PostgreSQL 18.1 `44/44` Vitest + concurrency matrix (`c=1, 10, 25, 50, 100` & `same1_c50`) + PG fail-closed outage probe | `0` errors / `0` deadlocks across `3,600` attempts; confirmed `CLOCK_SKEW_EXCEEDED` queue-delay explosion at `c>=25` (`342` at `c=50`, `414` at `c=100`, `579` at `same1_c50`) and `dbDownFailClosed=true` |
| `task-2609` (`audit_phase3def_and_hashes.py`) | Phase 3D 12-regime × 5-seed breakdown, Phase 3E paired before/after `flash_crash` & `extreme_crash` (20 seeds), Phase 3F latency sweep (`0..1000ms`), cancel-fill race, final SHA-256 checks | Confirmed `calm` `1.42%` Phase 3D false adverse rate & low predator recall; `extreme_crash` MaxDD cut `-55.4%` (`$94.31 -> $42.07`); `lat=500ms` boundary `allow_new=True`; all 18 checksums unchanged |

---

## 3. Final Post-Audit SHA-256 Read-Only Integrity Checksums

All audited baseline files, configurations, and source modules retained exact byte-for-byte parity after all test runs (`task-2609`):

| File | Size (bytes) | SHA-256 Checksum |
|---|---:|---|
| [aegis.env](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/aegis.env) | 1,197 | `c4f0e31dc5ef6e7df474c36c2c109dc50249d1f2247ff31561dddac142757c5c` |
| [instruments.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/instruments.json) | 2,122 | `39df89a8747b13d44115d1653764b98f42ddb1fa92ecabbf36dad81bfe9bbb45` |
| [bench/phase2_baseline_strategy.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/phase2_baseline_strategy.json) | 85,313 | `7af60159b55cc7cdb4893a3038a70ac3e859d68aa5edfe6def5db8088f5ea59a` |
| [bench/results.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/results.json) | 136,655 | `72f7c072cbe8894302866ddbfa7a52ede243740d5c22df4c9ef7f1659d7c1d23` |
| [bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md) | 22,078 | `4a2b5d680d56e593b07ae2d4868af3081c285c2bda05c5f1b2356306e48a755b` |
| [docs/strategy/PHASE_2_BASELINE_STRATEGY_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_2_BASELINE_STRATEGY_REPORT.md) | 10,658 | `e7454b7d295ec0296c9b950309d294a25e81da0c5cc2e753` |
| [src/quant-engine/app/quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/quoter.py) | 9,367 | `8d586882cd211634707eb3dc75fe3ca93043b97e55329df24abd79428efbe92a` |
| [src/quant-engine/app/strategy.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy.py) | 16,570 | `f116aa1fa049d6fcdea2f4894af1b8b081d93b62a4f13d4d93adf9d611d6f53f` |
| [src/quant-engine/app/engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py) | 12,262 | `47cfd38b25a5f35529aa3393255ddb8dc21dd77803d641e15b2aa75326881932` |
| [src/quant-engine/app/regime_detector.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/regime_detector.py) | 39,435 | `55c3d93c4fb156a800be994e4f7c3f42f48ba3b1635a5a4d4e1437beb7ff4e2e` |
| [src/quant-engine/app/adaptive_quoter.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/adaptive_quoter.py) | 38,092 | `1bc2c5badec3c080036c3f81b1987122e597127e27cc3cc09df599092edb71e3` |
| [src/quant-engine/app/toxicity.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/toxicity.py) | 47,010 | `58d29601a0646bb08794816fcec2ca544bc9761e4db6a518f2c13d6977defd7c` |
| [src/quant-engine/app/crash_protection.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/crash_protection.py) | 44,559 | `69fdaa8afe9f73b8906010eead00b012374a46e6c76218c15704a753def3ced6` |
| [src/quant-engine/app/latency_monitor.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/latency_monitor.py) | 51,150 | `72e6cb955524fd121b5904defc3bc65aaca092f0ebc9fac641141df108b9a2aa` |
| [src/quant-engine/app/strategy_bench.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/strategy_bench.py) | 46,814 | `7baf3f8754ec9909b7665afc6d516dec5bb0d3f98f655527a272ba1df80cf264` |
| [src/gateway/src/gateway.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/gateway.ts) | 92,909 | `028da759e1fc58ae2af715b45eb66a800fe1e056df16ef8dbdf6abaa6e470092` |
| [src/gateway/src/invariants.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/invariants.ts) | 15,761 | `52ca05188e1822ede7e169932dd537a3cfcedd48fddbb8f35bf6eae1022acc24` |
| [src/gateway/src/regret.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/regret.ts) | 15,804 | `40cefc7b607cf9a234276a90762b1a3ee65b13d45afcf1f4acb3192056de271e` |
