# SUBMISSION.md — Yubi Challenge Technical Report

- **Submission Header:** Problem #3 — Adversarial Market-Making Agent (`AegisMM`)
- **Candidate Name:** Madhuvarsu Rupesh Chandra Bhardwaj
- **Institution & Roll Identifier:** Vellore Institute of Technology - Amaravati | 23BCE8624
- **GitHub Repository Link:** https://github.com/rupesh6314/aegismm.git
- **Target Commit Hash:** `03ecdc4e49b44792d36e345141a922a640abbb69`

---

## 1. Problem Definition
Fixed-income dealers face asymmetric adverse-selection losses from informed ("predator") flow, yield jumps, and stale-quote sniping under latency spikes. The goal is an autonomous multi-bond market maker that adapts quotes continuously while enforcing fail-closed pre-trade risk, exact bond-math parity, and atomic persistence under high concurrency.

## 2. Solution Approach with Use Case
1. Run `make run` (`docker compose up --build -d --wait`) to boot PostgreSQL `16.6`, Redis `7.4.1`, Python Quant Core (`phase3_adaptive`), TypeScript Gateway, and React Dashboard in `<60s`.
2. Quant Core simulates 6 bonds (`GOVT-2Y` to `INFRA-15Y`), solves YTM/DV01, computes Avellaneda-Stoikov + Phase 3 spreads, and streams quotes/fills.
3. Gateway validates every fill inside an ACID PostgreSQL transaction before committing trades or rolling back rejected inventory.
4. Operators authenticate (`x-aegis-admin-token`) to switch profiles (`Phase 2`/`Phase 3`), inject chaos (shocks, latency, stale freeze), toggle kill switches, or inspect rule-based post-mortems.

**Decision Trade-Off & Rationale:** Decoupled pricing (Python) from risk enforcement (TypeScript + PostgreSQL). Cross-process serialization adds sub-millisecond overhead, but fail-closed isolation guarantees buggy quoting logic can never corrupt persisted exposure.

## 3. User Interface Design
Redesigned `src/dashboard` in a matte slate/obsidian (`#111214`/`#17191D`) institutional dealer palette: compact status masthead, 6-KPI strip, unified 6-bond quoting & Phase 3 defense blotter, pre-trade audit tape, equity-vs-regret chart, diverging signed DV01 risk ladder, and a 3-tab Chaos/Toxicity/Regret drawer.

## 4. System Architecture & Technical Approach
- **Math Formulation:** Reservation price $r = s - q\gamma\sigma_p^2\tau$; spread $\delta^a+\delta^b = \gamma\sigma_p^2\tau + \frac{2}{\gamma}\ln(1+\frac{\gamma}{\kappa})$. Safeguarded Newton-Raphson solves YTM $y$ across `ACT/ACT`, `ACT/365`, `ACT/360`, and `30/360`, with $\text{DV01} = \frac{D_{\text{mod}}\cdot P}{10000}$.
- **Runtime Primitives:** FastAPI + NumPy EWMA volatility (`src/quant-engine`) runs `MarketRegimeDetector`, `AdaptiveQuoter`, `AdvancedToxicityAnalyzer`, `CrashAndInventoryProtector`, and `LatencyExecutionMonitor`. Gateway (`src/gateway`) uses `pg.Pool` (`max=60`), Redis Streams (`XAUTOCLAIM` recovery + DLQ), config-hash parity (`269c5e39177f2b3b...`), and `policy_outbox`.

## 5. Invariants, Concurrency & Edge Conditions
- **Invariants:** Ordered fail-closed gates: `INVALID_INPUT`/`UNKNOWN_INSTRUMENT`, `KILL_SWITCH_ACTIVE`, `CLOCK_SKEW_EXCEEDED` (`±250ms`), `STALE_QUOTE_TTL` (`500ms`), per-bond inventory (`100–250`) and `$55,000` notional limits (allowing risk-reducing unwinds), `15%` (`$1,500`) drawdown lock, `5%`/`50bps` fat-finger bands, and `45%` rolling toxicity throttle (`30`-fill window, `1500ms` expiry).
- **Concurrency & Edge Tests:** `50`-connection `FOR UPDATE` races and duplicate `order_id` retries (`0` double-fills), `±150ms` clock-skew isolation, `2000ms` latency attacks, `-1200bps` crashes, and `14` Redis crash-recovery scenarios (`75/75` pytest, `21/21` `mypy --strict`, `48/48` Vitest in `PGlite` and live Postgres+Redis).

## 6. Empirical Benchmarks & Performance Metrics
Measured locally (`i5-1155G7`, 8 cores, Win32, PostgreSQL `18.1`, `2000` samples) and held-out seeds (`3001..3050`, 6 bonds, `100` ticks, `dt=0.1s`):
- **Gateway Pipeline:** `c=1`: **115.90/s** (`p50=8.32ms`, `p95=15.89ms`, `p99=23.13ms`); `c=10`: **151.72/s** (`p99=139.94ms`); `same_asset_50way`: **166.98/s** (`p99=839.03ms`); `diff_asset_50way`: **87.24/s** (`p99=1528.24ms`).
- **Held-Out Results:** `0` committed violations, `0` double-fills, `16,846` pre-commit rejections (`extreme_crash` overshoot `0.00` vs naive `1578.58` USD). Calibration cut `normal_mean_reverting` false `HIGH_VOLATILITY` rate from `43.7%` to **`0.57%`** and improved Sharpe on **11/12 regimes** (`extreme_crash` `-123.2 -> +24.7`).

## 7. Trade-Off Analysis & Scalability Limits
Row-locking `engine_runs` plus ordered `positions` (`FOR UPDATE`) trades horizontal write scaling for strict portfolio notional safety. Under `10×` (`50`-writer) load, `pg_stat_activity` shows `Lock:tuple` (`35,723`) and `Lock:transactionid` (`729`) waits capping multi-symbol throughput at **87.24/s** (`p99=1528ms`), whereas lockless portfolio reads reach **1877.96/s** (`p99=71.96ms`). **10× Remediation:** Shard writes per symbol (`positions WHERE run_id=$1 AND symbol=$2 FOR UPDATE`) using `100ms` coordinator-allocated notional budgets and lock-free monotonic `halted` reads.

## 8. AI Assistance Audit Log (Mandatory)
- **Tools Used:** Antigravity IDE agentic assistant (Gemini LLM models) for TypeScript/Python scaffolding, test generation, and UI redesign.
- **Documented Flaw & Fix:** AI-generated clock-skew checks originally sampled `now()` *inside* the locked PostgreSQL transaction in `submitFillAtomic`. Under `50`-way concurrency, normal lock queue delays (`p99=1.5s`) triggered false `CLOCK_SKEW_EXCEEDED` rejections on valid quotes. **Fix:** Captured `ingressNowMs` before lock acquisition, isolated `internalQueueDelayMs = evalNowMs - ingressNowMs` (`src/gateway/src/gateway.ts`), and added `test_clock_skew.ts` + 50-way Postgres burst tests (`0` false skew errors).
