# AegisMM — Yubi Tournament Requirements & Gap Analysis (Phase 2A)

- **Date:** 2026-12-06
- **Status:** Official external tournament wire specification **UNAVAILABLE** in repository, workspace documents, local PDF extracts, or public search results.
- **Compliance Decision (Phase 2 Rule 5 & Phase 2E):** Zero guessed `/api/agent/*` endpoints or speculative exchange adapters have been implemented. Tournament adapter implementation is deferred (**NOT APPLICABLE** in Phase 2) pending official organizer specification.

---

## 1. Sources Inspected

- Workspace docs & configs: `README.md`, `SUBMISSION.md`, `aegis.env`, `instruments.json`, `Makefile`, `docker-compose.yml`, `.github/workflows/ci.yml`
- Quant Engine & Gateway interfaces: `src/quant-engine/app/main.py`, `src/quant-engine/app/strategy.py`, `src/quant-engine/app/models.py`, `src/gateway/src/gateway.ts`, `src/gateway/src/types.ts`
- Prior session materials: verbatim excerpts of `VIT X Yubi Assignment (1).pdf` (Problem Statement 3 & Page 1 Bonus Track)
- Web lookup for public Yubi Engineering Campus Challenge / VIT Problem Statement 3 API docs: no public exchange/agent wire specification exists.

---

## 2. Requirement Classification Matrix

### A. Verified Requirements (Explicitly Documented in Assignment / Repo)

| Area | Verified Requirement | Source Evidence | Current AegisMM Mapping |
|---|---|---|---|
| Problem Statement 3 Core Objective | Architect an automated market-making agent capable of executing profitable quoting strategies while remaining resilient against adverse selection and toxic order flow. | `VIT X Yubi Assignment (1).pdf` (Problem Statement 3) | `AvellanedaStoikovQuoter` + `JumpVolatilityDetector` + `ToxicityTracker`/`RegretTracker` + `InvariantValidator` |
| Bonus Track Tournament | Candidates tackling Problem Statement 3 automatically enter an open algorithmic trading tournament with a real-time leaderboard, culminating in a live head-to-head final round against competing submissions. | `VIT X Yubi Assignment (1).pdf`, Page 1 Bonus Track section | In-process `MarketMakingStrategy` (`strategy.py`) + isolated `AegisMMStrategy` ready to wrap once protocol is provided |
| Technical Submission Bundle | GitHub repository link, target commit hash, candidate metadata, architecture walkthrough, quantitative rationale, benchmarks, fail-closed safety guarantees, and AI oversight log. | `SUBMISSION.md`, `README.md` | Present in `SUBMISSION.md` (requires final commit hash & updated Phase 2 benchmarks + `NO_GIT_REPO` initialization before final handoff) |
| Architectural Evaluation Focus | Evaluated on real systems & trading trade-offs (latency vs. accuracy, adversarial flow vs. stability, compliance vs. automation) with single-command stack reproducibility (`make run`, `make test`). | `Makefile`, `docker-compose.yml`, `SUBMISSION.md` | Polyglot Python Quant Core + Node.js/PostgreSQL Invariant Gateway + Redis Streams + React Terminal |

### B. Requirements Inferred (Present in Internal Simulator Defaults — Unconfirmed for Live Tournament)

| Area | Internal AegisMM Assumption | Source | Risk if Tournament Differs |
|---|---|---|---|
| Asset Class & Currency | 6 fixed-income INR-style bond instruments (`GOVT-2Y`, `NBFC-AA-3Y`, `CORP-AAA-5Y`, `PSU-AAA-7Y`, `GOVT-10Y`, `INFRA-15Y`, face value `100.0`). | `instruments.json` | Tournament may trade equities, FX, futures, or different bond symbols (`₹99`/`₹101` examples appear in assignment text). |
| Tick Frequency | `100ms` simulation tick cadence (`AEGIS_TICK_INTERVAL_SEC=0.1`). | `aegis.env` | Exchange loop may push ticks at 10ms, 250ms, 1s, or event-driven order-book arrivals. |
| Capital & Risk Limits | `initial_capital=10000`, `max_notional_exposure=55000`, `max_drawdown_pct=0.15`, per-symbol inventory caps (`100`–`250`). | `aegis.env`, `instruments.json` | Tournament harness may assign a different starting capital, margin rule, or hard position cap. |
| Toxicity Horizon | `+100ms`, `+500ms`, `+1000ms` markout probes with `1.5 bps` threshold, `warn=0.25`, `max=0.45`. | `aegis.env`, `regret.ts`, `toxicity.py` | Different tick intervals or liquidity may require scaling markout horizons. |
| Quote Semantics | Continuous two-sided quotes per instrument replaced each tick with 500ms TTL. | `quoter.py`, `aegis.env` | External matching engine may require explicit `CANCEL` + `NEW` order IDs or support rate-limited `REPLACE`. |

### C. Unknown Requirements (Must Be Obtained From Yubi Organizers)

| Parameter / Question | Why Unknown / Impact |
|---|---|
| **1. Agent Execution & Submission Format** | Will Yubi host our Docker image / Python package inside their tournament runner, or call an HTTP/WebSocket endpoint we host, or require a Python class implementing a specific base SDK? |
| **2. Wire Protocol & Auth** | Exact transport (`HTTP REST`, `WebSocket`, `gRPC`, `FIX`, or Redis/Kafka topic), authentication scheme (API key, JWT, HMAC signature), and TLS requirements. |
| **3. Input Market-Data Schema** | Exact JSON/binary fields for order book updates (L1 top-of-book vs L2 levels, `bid/ask` arrays vs maps, sequence numbers, exchange timestamp unit `ms`/`us`/`ns`, heartbeat messages). |
| **4. Output Quote / Order Schema** | Exact payload for submitting/canceling quotes (single two-sided quote vs dual limit orders, `client_order_id`, time-in-force `GTC`/`IOC`/`FOK`, lot/tick rounding rules). |
| **5. Execution & Fill Semantics** | Synchronous fill response vs async fill webhook/WS push; partial fill support; self-trade prevention; queue priority (price-time FIFO vs pro-rata). |
| **6. Supported Instruments & Reference Terms** | Exact instrument identifiers, tick sizes, lot sizes, price vs yield quoting convention, and accrued interest handling. |
| **7. Frequencies, Rate Limits & Latency SLAs** | Market-data broadcast rate, maximum quotes/cancels per second, response timeout before quote skip/expiry, and penalty for missed heartbeats. |
| **8. Fees, Rebates & Transaction Costs** | Maker rebate / taker fee schedule (bps), exchange/clearing fees, short-sell borrow costs, and funding costs on overnight or intraday inventory. |
| **9. Competition Scoring Criteria** | Official leaderboard formula: raw terminal equity, risk-adjusted return (Sharpe/Sortino), drawdown penalty, spread/uptime quoting obligations, or head-to-head final tiebreakers. |
| **10. Round Duration, Restarts & Resource Limits** | Match length (minutes vs hours), state reset expectations between rounds, crash/reconnect grace behavior, CPU/RAM container quotas, and network egress restrictions. |

---

## 3. Readiness of Internal Strategy Boundary for Future Integration

Once Yubi provides the specification answers above, the core decision logic is **already decoupled from FastAPI/Redis/Postgres simulator plumbing** via `MarketMakingStrategy.on_tick(snapshot, context)` (`src/quant-engine/app/strategy.py`) and the deterministic invariant validator (`src/quant-engine/app/invariant_port.py` / `src/gateway/src/invariants.ts`). No changes to core quoting math are needed to write a thin protocol adapter in a later phase once the official schema is known.
