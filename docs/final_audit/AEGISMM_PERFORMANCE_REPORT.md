# AegisMM — System Performance & Latency Report

- **Audit Date:** 2026-12-06
- **Database Measured:** Live PostgreSQL `18.1` (`port 55436`, `pg.Pool` max `60` in existing bench; fresh `audit_pg18_concurrency.mjs` run during this audit) and WASM `@electric-sql/pglite` `0.2.17`
- **Redis & Container Performance:** **`BLOCKED`** (`ECONNREFUSED 127.0.0.1:6379`; `docker`, `make`, `redis-server` missing on Windows host)

---

## 1. Live PostgreSQL 18.1 Gateway Concurrency Benchmark (Fresh Audit Measurement)

Executed via `audit_pg18_concurrency.mjs` (`task-2537`, live PostgreSQL 18.1 `C:\Program Files\PostgreSQL\18\bin\postgres.exe`):

| Case | Concurrency | Symbols | Attempted | Accepted | Rejected | Errors / Deadlocks | Throughput (verdicts/s) | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) | Primary Rejection Causes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `diff6_c1` | 1 | 6 | 300 | 175 | 125 | 0 / 0 | **147.68** | 6.57 | 9.81 | 11.07 | 26.45 | `MAX_TOXIC_FILL_RATE` (`125`) |
| `diff6_c10` | 10 | 6 | 500 | 273 | 227 | 0 / 0 | **228.62** | 41.37 | 60.55 | 107.46 | 122.43 | `MAX_TOXIC_FILL_RATE` (`227`) |
| `diff6_c25` | 25 | 6 | 600 | 208 | 392 | 0 / 0 | **228.77** | 96.01 | 223.13 | 351.83 | 442.12 | `MAX_TOXIC_FILL_RATE` (`389`), **`CLOCK_SKEW_EXCEEDED` (`22`)** |
| `diff6_c50` | 50 | 6 | 800 | 117 | 683 | 0 / 0 | **200.31** | 217.39 | 584.99 | 791.15 | 814.14 | `MAX_TOXIC_FILL_RATE` (`616`), **`CLOCK_SKEW_EXCEEDED` (`342`)** |
| `diff6_c100` | 100 | 6 | 800 | 61 | 739 | 0 / 0 | **210.78** | 302.36 | 1430.78 | 1777.85 | 1907.40 | `MAX_TOXIC_FILL_RATE` (`577`), **`CLOCK_SKEW_EXCEEDED` (`414`)** |
| `same1_c50` | 50 | 1 | 600 | 11 | 589 | 0 / 0 | **161.83** | 276.21 | 543.62 | 708.71 | 754.82 | **`CLOCK_SKEW_EXCEEDED` (`579`)**, `MAX_TOXIC_FILL_RATE` (`406`) |

### Cross-Check vs. Stored Phase 2 Baseline ([bench/results.json](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/results.json), [bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md#L193-L212))

- `concurrency_1` (`1` sym): `115.90 V/s` (`p50=8.32ms, p99=23.13ms, 0 rejected`)
- `concurrency_10` (`1` sym): `151.72 V/s` (`p50=65.28ms, p99=139.94ms, 0 rejected`)
- `same_asset_50way` (`1` sym): `166.98 V/s` (`p50=332.58ms, p99=839.03ms`, `1,160 / 2,000` rejected)
- `diff_asset_50way` (`6` sym): `87.24 V/s` (`p50=528.92ms, p99=1528.24ms`, `1,749 / 2,000` rejected; `pg_stat_activity` `Lock:tuple=35723`)
- **Throwaway Narrow-Lock Reference (unmerged):** Removing the global `engine_runs FOR UPDATE` lock lifted 50-way throughput to `721.56 V/s` (`same_asset`, `p99=189.93ms`) and `1,877.96 V/s` (`diff_asset`, `p99=71.96ms`).

### Concurrency Architecture Conclusion

- PostgreSQL serialization guarantees **zero errors, zero deadlocks, and zero committed violations** up to `c=100`.
- **Critical Bottleneck (`AUD-CRIT-06`):** Total throughput plateaus around `~210–229 V/s` (reject-heavy) or `~87–167 V/s` (accept-heavy) due to `engine_runs FOR UPDATE` + 6-row `positions` locking, and queue wait times above `250ms` at `c>=25` trip `CLOCK_SKEW_EXCEEDED`.

---

## 2. Quant Engine CPU Throughput & Phase 3 Module Overhead

Measured cleanly in `task-2523` (combined Phase `3B` + `3C` + `3E` + `3F` stack over `2,000` sequential ticks across single symbol pipeline) alongside isolated Phase 3F measurements ([PHASE_3F_LATENCY_AWARENESS_REPORT.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docs/strategy/PHASE_3F_LATENCY_AWARENESS_REPORT.md#L74-L79)):

- **Combined Phase 3B+3C+3E+3F Stack (`2,000` ticks):**
  - Total elapsed CPU time: **`6,954.4 ms`** (**`~288 ticks/sec`**)
  - Latency distribution: **`p50 = 2.9619 ms`**, **`p95 = 6.2661 ms`**, **`p99 = 12.0781 ms`**, **`max = 94.3472 ms`**
- **Isolated `strategy.quote()` CPU (`PHASE_3F` report):** `0.1400 ms` (`calm`) to `0.2040 ms` (`high_latency` `p95`).
- **Assessment:** `~288 ticks/sec` easily meets the simulator's `10 Hz` (`100 ms/tick`) multi-bond cadence (~`2–3 ms` per tick vs `100 ms` tick budget), though per-tick `p99` (`12.08 ms`) and occasional `94.35 ms` GC/math outliers warrant caching bond Newton-Raphson solves / YTM derivatives across unchanged quotes if pushing `>100 Hz` ticks.

---

## 3. Test Execution Performance & Infrastructure Constraints

| Suite / Runner | Configuration | Duration | Outcome & Bottleneck |
|---|---|---:|---|
| Python `pytest -c pyproject.toml -v` | `.venv` Python 3.10.11 | `242.68s` | **`69/69 PASS`** (`test_e2e_5_seeds_x_2_regimes` Node spawn + `test_strategy_bench_repro` dominate runtime) |
| Python `mypy --strict app` | `.venv` Python 3.10.11 | `~5s` | **`0 issues across 20 source files`** |
| Gateway Vitest (Live PG 18.1) | `AEGIS_TEST_INFRA=real` | **`36.32s`** | **`44/44 PASS` (`12/12` files)** |
| Gateway Vitest (Default PGlite) | `npx vitest run` (parallel workers) | `107.31s` | **`42/44 PASS` (`2 TIMEOUT FAILURES` `37.1s` / `41.0s > 30s`)** due to parallel WASM initialization & CPU contention (`AUD-MED-01`) |
| Gateway Vitest (Serialized PGlite) | `npx vitest run --no-file-parallelism` | `94.58s` | **`44/44 PASS` (`12/12` files)** |
| Dashboard (`tsc + vite build`) | Node v22.13.1 | `25.78s` | **`PASS`** (`dist/assets/index-D22Fhjd.js 603.51 kB`, triggers >500 kB chunk warning `AUD-LOW-04`) |
| Redis Streams 14-Scenario Verify | `REDIS_URL=redis://127.0.0.1:6379` | `<1s` | **`BLOCKED`** (`ECONNREFUSED`) |
