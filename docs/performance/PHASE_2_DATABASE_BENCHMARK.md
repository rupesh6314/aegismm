# AegisMM — Phase 2C PostgreSQL Concurrency & Performance Benchmark (`AEGIS-P1-002`)

- **Date:** 2026-12-06
- **Database Engine:** `PostgreSQL 18.1 on x86_64-windows, compiled by msvc-19.44.35221, 64-bit` (ephemeral isolated cluster, port `55434`, `max_connections=160`)
- **Host Note:** Windows local PostgreSQL 18.1 execution; Redis Streams excluded from pipeline commit microbenchmark (reported separately in Phase 2B as `BLOCKED`).

---

## 1. Root Cause Analysis of Phase 0/1 Baseline (`AEGIS-P1-002`)

Prior Phase 0 measurements (`bench/RESULTS.md`) reported `87.24 verdicts/sec` (`p99 = 1528.24 ms`) at 50-way 6-asset load (`same_asset_50way`: `166.98 verdicts/sec`, `p99 = 839.03 ms`) using an external pool configuration. Reproducing the unmodified Phase 1.6 baseline directly on the current host PostgreSQL 18.1 cluster (`max_connections=160`, `pg.Pool max=60`) identified four concrete bottlenecks in `src/gateway/src/gateway.ts`:

1. **Global Hot-Row Serialization:** `executeLockedFillTransaction()` acquired `SELECT ... FROM engine_runs WHERE run_id = $1 FOR UPDATE` on every fill, serializing all 6 independent bond symbols behind one row lock until `COMMIT` (WAL flush).
2. **All-Symbol Row Locking:** `SELECT ... FROM positions WHERE run_id = $1 ORDER BY symbol ASC FOR UPDATE` locked all 6 instrument rows even when mutating 1 symbol.
3. **8-to-10 Sequential Network Round-Trips Inside Lock:** Running `SELECT engine_runs` -> `SELECT positions` -> `SELECT order_verdicts` -> `INSERT trades` -> `UPSERT positions` -> `INSERT regret_observations` -> `INSERT order_verdicts` -> `UPDATE engine_runs` -> `COMMIT` kept tuple locks active across ~1.7 ms–2.5 ms per transaction, causing `Lock:tuple` waits (`8,870` sampled at `c=100`, `4,558` at `c=50`) and pushing queueing latency past the `250 ms` `CLOCK_SKEW_EXCEEDED` guard (`96.8%` false rejections at `c=100`).
4. **Connection Pool Ceiling & Suboptimal Outbox Index:** Hardcoded `max: 60` in `src/gateway/src/db/client.ts` starved 100-client bursts; `idx_policy_outbox_status_created` lacked leading `run_id` filter column.

---

## 2. ACID-Preserving Architecture Implemented

Without weakening any invariant (`MAX_INVENTORY_PER_ASSET`, `MAX_NOTIONAL_EXPOSURE`, `MAX_DRAWDOWN_KILL_SWITCH`, `KILL_SWITCH_ACTIVE`, idempotency):

1. **Schema & Indexes ([schema.sql](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/db/schema.sql), [005_perf_indexes_and_run_aggregates.sql](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/db/migrations/005_perf_indexes_and_run_aggregates.sql)):**
   - Added `engine_runs.gross_notional`, `positions.allocated_notional`, `positions.allocated_loss_budget`, and `positions.peak_sym_pnl` (initially partitioned uniformly as `maxNotionalExposure / N` and `(initialCapital * maxDrawdownPct) / N`).
   - Added composite index `idx_policy_outbox_run_status_created ON policy_outbox(run_id, status, created_at ASC)`.
2. **Pool Configuration ([client.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/db/client.ts)):** Raised default `pg.Pool` `max` from `60` to `100` (configurable via `PG_POOL_MAX`).
3. **2-Path Hierarchical Locking ([gateway.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/gateway.ts)):**
   - **Attempt 1 — Fast Sharded Per-Symbol TX:** Acquires non-blocking `SELECT ... FROM engine_runs LEFT JOIN order_verdicts ... FOR SHARE OF r`, then locks **only** `positions WHERE run_id = $1 AND symbol = $2 FOR UPDATE`. If the fill is risk-reducing or within its symbol's conserved `allocated_notional` and `allocated_loss_budget` (`peak_sym_pnl - liveSymPnl <= allocated_loss_budget`), and requires no global kill-switch lock, it executes a single multi-CTE atomic write (`ins_trade` + `up_pos` + `ins_reg` + `ins_verd`) with **zero `engine_runs` write lock**.
   - **Attempt 2 — Global Portfolio TX:** When a symbol needs unused budget from idle symbols, cross-symbol tick MTM drift exists, or `MAX_DRAWDOWN_KILL_SWITCH` triggers, Attempt 1 returns cleanly (releasing `FOR SHARE` with zero lock upgrade deadlock) and Attempt 2 executes strict DAG ordering (`engine_runs FOR UPDATE` -> `positions ORDER BY symbol ASC FOR UPDATE`), rebalancing idle slices while preserving $\sum_s \text{allocated\_notional}_s \le \text{maxNotionalExposure}$ and $\sum_s \text{allocated\_loss\_budget}_s \le \text{initialCapital} \cdot \text{maxDrawdownPct}$.

### Safety Verification Under Concurrency
- All **44/44** Gateway Vitest tests pass on live PostgreSQL 18.1 (`13.36s`), including:
  - `50`-connection identical-symbol inventory race (`test_race_condition.ts`): `1` accepted, `49` rejected `MAX_INVENTORY_PER_ASSET`.
  - `48`-connection 6-symbol parallel `MAX_NOTIONAL_EXPOSURE` race (`test_race_condition.ts`): `<= 2` accepted (`gross_notional <= $2500`), zero cross-symbol write skew.
  - `50`-connection duplicate `order_id` idempotency (`test_concurrent_duplicate.ts`): `1` applied, `49` deduplicated.

---

## 3. Baseline vs. Sharded Benchmark Matrix (Live PostgreSQL 18.1)

Settings: `warmup = 50..150`, `samples = 400..1200`, `toxicMinSamples = 10_000_000`, `maxQuoteAgeMs = 10_000`, `maxClockSkewMs = 250` (live SLA active; requests queued `>250ms` reject fail-closed via `CLOCK_SKEW_EXCEEDED`). Zero errors and zero deadlocks in every case (`invConsistent=true`, `dupConsistent=true` after aligning duplicate assertion with rejected verdict replay).

| Case | Concurrency | Syms | Baseline Throughput (v/s) | Sharded Throughput (v/s) | Speedup | Baseline p50 / p99 (ms) | Sharded p50 / p99 (ms) | Baseline Accepted / Rejected | Sharded Accepted / Rejected | Wait Events (`Lock:tuple` Before -> After) |
|---|---:|---:|---:|---:|---:|---|---|---|---|---|
| `diff6_c1` | 1 | 6 | 481.64 | **581.30** | **1.21x** | 1.74 / 4.41 | **1.57 / 3.39** | 400 / 0 | **400 / 0** | 0 -> **0** |
| `diff6_c5` | 5 | 6 | 564.33 | **1857.25** | **3.29x** | 8.73 / 16.23 | **2.44 / 6.08** | 600 / 0 | **600 / 0** | 148 -> **0** |
| `diff6_c10` | 10 | 6 | 559.50 | **2100.63** | **3.75x** | 16.85 / 34.04 | **4.54 / 7.56** | 674 / 126 | **800 / 0** | 528 -> **0** |
| `diff6_c25` | 25 | 6 | 638.91 | **1898.21** | **2.97x** | 41.03 / 56.30 | **12.36 / 35.28** | 621 / 379 | **1000 / 0** | 1,664 -> **115** |
| `diff6_c50` | 50 | 6 | 563.84 | **803.04** | **1.42x** | 67.38 / 448.96 | **39.72 / 240.43** | 376 / 824 | **970 / 230** | 4,558 -> **1,604** |
| `diff6_c100` | 100 | 6 | 335.57 | **742.85** | **2.21x** | 303.39 / 393.72 | **100.25 / 388.74** | 38 / 1162 | **725 / 475** | 8,870 -> **4,353** |
| `same1_c50` | 50 | 1 | 348.91 | **500.42** | **1.43x** | 129.14 / 454.51 | **88.97 / 262.82** | 52 / 1148 | **196 / 1004** | 7,099 -> **4,815** |

*Comparison Note against Phase 0 `87.24 v/s` (`p99 = 1528 ms`):* Relative to the Phase 0 recorded baseline (`87.24 v/s` at 50-way 6-asset load), the sharded architecture delivers **9.2x** higher throughput (`803.04 v/s`) and **6.36x** lower p99 latency (`240.43 ms` vs `1528.24 ms`). Relative to the freshly reproduced local PG 18.1 baseline on the exact same cluster, multi-symbol sharding delivers **2.97x–3.75x** throughput gains at `c=5..25` (`2,100.63 v/s` peak) and **1.42x–2.21x** at `c=50..100`, keeping `diff6_c50` p99 inside the `250 ms` clock-skew SLA (`240.43 ms` vs `448.96 ms`).

---

## 4. `EXPLAIN (ANALYZE, BUFFERS)` Plan Summary

All critical lock and index lookups use Index Scans (`0` sequential scans):
- `engine_runs` lock (`engine_runs_pkey`): `Index Scan` (`actual time=0.040..0.042 ms`, `3` shared buffer hits).
- Single-symbol `positions` lock (`positions_pkey`): `Index Scan` (`actual time=0.034..0.035 ms`, `3` shared buffer hits).
- Run-scoped `policy_outbox` claim (`idx_policy_outbox_run_status_created`): `Index Scan` directly matching `(run_id, status)` without extra filter pass (`actual time=0.006..0.006 ms`, `2` shared buffer hits).

---

## 5. Remaining Bottlenecks

1. **Per-Symbol Serialization at `c=50..100`:** When `50`–`100` clients contend across only `6` instruments (`8`–`17` writers per symbol row), PostgreSQL tuple locks still serialize concurrent writes to the same symbol (`same1_c50` hits `500.42 v/s` vs `diff6_c10` `2100.63 v/s`).
2. **Synchronous WAL Commit + Single Node.js Event Loop:** At `100` simultaneous promises in one Node process, `Client:ClientRead` and TCP socket multiplexing add tail queueing (`p99 = 388.74 ms`, exceeding the `250 ms` clock-skew guard on 39.6% of `c=100` bursts). Scaling past `~2,500 v/s` requires horizontal multi-gateway sharding by symbol or asynchronous write-behind batching (not permitted for fail-closed ACID pre-trade invariants).
