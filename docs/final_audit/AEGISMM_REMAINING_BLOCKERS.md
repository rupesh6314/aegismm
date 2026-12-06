# AegisMM — Remaining Blockers & Prioritized Remediation Roadmap

- **Audit Date:** 2026-12-06
- **Goal:** Exact sequence required to move AegisMM from **`NOT READY`** to **`TOURNAMENT READY`** with zero bypassed gates.

---

## P0 — Mandatory Hard Blockers (Must Complete Before Any Tournament Run)

1. **`P0-A` | Wire & Calibrate Phases 3B–3I (`AUD-CRIT-02`, `AUD-CRIT-03`, `AUD-HIGH-01`, `AUD-HIGH-03`, `AUD-HIGH-04`):**
   - Complete **Phase 3G** calibration experiments: replace global volatility ratios in `regime_detector.py` with per-instrument online baselines / fast-slow EWMA ratios so `normal_mean_reverting` false-positive `HIGH_VOLATILITY` drops from `43.7%` (`68.0%` on `GOVT-2Y`) to `< 5%`; tune `AdvancedToxicityAnalyzer` `vol_z_adverse_threshold` to recover `predator_flow` recall without losing `calm` specificity (`1.42%`); calibrate `CrashAndInventoryProtector` reversible jump vs persistent crash boundary.
   - Connect `MarketRegimeDetector`, `AdaptiveQuoter`, `AdvancedToxicityAnalyzer`, `CrashAndInventoryProtector`, and `LatencyExecutionMonitor` behind an explicit strategy profile/toggle in [engine.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/engine.py), then execute **Phase 3H** (risk-adjusted Sharpe/MaxDD evaluation) and **Phase 3I** (full 12-regime benchmark proving positive fee-adjusted recovery vs Phase 2).
2. **`P0-B` | Fix PostgreSQL Lock-Queue `CLOCK_SKEW_EXCEEDED` Bug (`AUD-CRIT-06`):**
   - Measure incoming quote timestamp skew at HTTP/Redis ingress (`arrivalNowMs`) *before* waiting on `engine_runs FOR UPDATE`, and separately cap maximum internal gateway queue delay (and/or apply sharded per-symbol locks as designed in [bench/RESULTS.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/bench/RESULTS.md#L214)) so `c=50..100` bursts do not falsely reject valid fills as `CLOCK_SKEW_EXCEEDED`.
3. **`P0-C` | Authenticate `POST /api/trades` & Lock Down Compose Secrets (`AUD-CRIT-05`, `AUD-HIGH-02`):**
   - Require `isAuthorizedOperator(req)` / HMAC service credentials on `POST /api/trades` ([gateway.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/gateway.ts#L2276)) and `/api/postmortem` ([gateway.ts](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/gateway/src/gateway.ts#L2529), [main.py](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/quant-engine/app/main.py#L137)); remove hardcoded fallback tokens from [docker-compose.yml](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/docker-compose.yml).
4. **`P0-D` | Execute Live Docker & Redis Streams Verification (`AUD-CRIT-01` / `AEGIS-P0-003`):**
   - Run on a Linux/Docker Desktop host (or Windows with Docker Desktop + WSL2 Redis 7): verify `<3 min` cold-boot (`docker compose up --build`), execute `node scripts/verify_redis_14_scenarios.mjs` against real Redis, execute `AEGIS_TEST_INFRA=real REDIS_URL=redis://127.0.0.1:6379 npx vitest run`, verify `XAUTOCLAIM` recovery across consumer crash + DLQ (`aegis:stream:ticks:dlq`), and fix `reclaimPendingEntries` `'0-0'` cursor pagination (`AUD-MED-04`).
5. **`P0-E` | Implement & Verify External Yubi Tournament Adapter (`AUD-CRIT-04` / `AEGIS-P1-004`):**
   - Obtain official Yubi tournament venue protocol specification, build order/market-data transport adapter, and pass end-to-end sandbox replay.

---

## P1 — High Priority Reliability, UI & Submission Gates

6. **`P1-A` | Stabilize Default Gateway Vitest Harness (`AUD-MED-01`) & HTTP Feedback Timeout (`AUD-HIGH-05`):**
   - Add `src/gateway/vitest.config.ts` setting single-worker / serialized PGlite execution (`fileParallelism: false` when `AEGIS_TEST_INFRA !== 'real'`) so default `npm test` stops timing out at `>30s` (`2/44` failed in `task-2640`), and raise/make configurable the `300ms` HTTP fallback timeout in `sendPolicyFeedback()` so CPU spikes do not falsely drop sync feedback (`test_p0_kill_switch_feedback.ts:184`).
7. **`P1-B` | Implement Phase 3K Dashboard Controls (`AUD-CRIT-03`, `AUD-LOW-02`, `AUD-LOW-04`):**
   - Surface per-bond Phase 3 regime, detector confidence, adaptive spread multiplier, crash protection state, and toxicity classification in [App.tsx](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/src/dashboard/src/App.tsx); rename `"AI Post-Mortem"` honestly; split Vite chunks (`>500 kB`).
8. **`P1-C` | Initialize Git Commit Provenance & Refresh [SUBMISSION.md](file:///c:/Users/rupes/Downloads/New%20folder%20(3)/SUBMISSION.md) (`AUD-HIGH-06`):**
   - Initialize `.git` at final sign-off, commit clean tree (removing `bench/throwaway_narrow_lock.json` `AUD-LOW-03`), replace placeholder headers and stale `5/5` test counts in `SUBMISSION.md` with exact verified outputs.

---

## P2 / P3 — Financial Precision & Tooling Hygiene

9. **`P2-A` | Close `LatencyExecutionMonitor` `500ms` + `1002ms` E2E Edge Boundary (`AUD-MED-03`):** Escalate to `WITHDRAW_QUOTES` whenever `p95_e2e_ms` exceeds a hard safety ceiling even when `md_age_ms == 500.0`.
10. **`P2-B` | Align `Makefile` Python `.venv` Path (`AUD-MED-02`), `bond_analytics.py` `day_count` (`AUD-MED-05`), and `market_sim.py` `DEFAULT_INSTRUMENTS` (`AUD-LOW-01`).**
